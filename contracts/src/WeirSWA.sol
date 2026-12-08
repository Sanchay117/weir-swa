// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {AutoStreamVault} from "./AutoStreamVault.sol";
import {MockF02RewardActor} from "./MockF02RewardActor.sol";
import {PendingOp, Share, WeightRecord, WeightRecordUpdate, WeirConstants} from "./WeirTypes.sol";

/// @title WeirSWA
/// @notice Reference Solidity implementation of Weir automatic streams as an ERC-7201
///         namespaced extension alongside Solstice's StreamWeightActor volume gate.
/// @dev Key invariants enforced on-chain:
///      1. Automatic reweights ALWAYS route through cancellable SetWeightRecords (never StepWeightRecords),
///         so either multisig owner retains unilateral 7-day cancelPendingWeight veto.
///      2. Automatic reweights are blocked inside [quarterEnd - HOLD, gateChecked], guaranteeing
///         quarterlyGateCheck() is never blocked by PendingWeightWrite.
///      3. Each automatic stream deploys a non-reverting AutoStreamVault as its sole f02 recipient
///         with monotonic StreamId >= 100, eliminating 64-recipient tombstone-locking DoS.
///      4. Mandatory lock duration >= 2 * HOLD blocks flash-locking; burn-anchor k = 85% blocks wash & cartel capture.
contract WeirSWA {
    // Exact ERC-7201 storage slot pinned in test/StorageSlots.t.sol:
    // keccak256(abi.encode(uint256(keccak256("filecoin.solstice.weir.storage")) - 1)) & ~bytes32(uint256(0xff))
    bytes32 public constant WEIR_STORAGE_SLOT =
        0x9cc1e72981c5ae6b7a7682d9b18f0667305814dc68223dfdbe6144d8b111c600;

    address payable public constant BURN_SINK = payable(address(0x000000000000000000000000000000000000dEaD));

    struct AutoStream {
        bool active;
        uint64 id;
        address creator;
        address vault;
        uint64 openedEpoch;
        uint64 activationEpoch;
        uint256 initBurn;
        uint256 bond;
        uint256 eligibleLocked;
        int256 periodNetFlow;
        uint256 flooredFlowEma;
        uint256 periodFeeBurn;
        uint256 burnEma;
        uint256 bootstrapUsed;
        uint64 agePeriods;
    }

    struct LockPosition {
        address locker;
        uint64 streamId;
        uint256 amount;
        uint64 unlockEpoch;
        uint256 weightedAmount;
        bool withdrawn;
    }

    /// @custom:storage-location erc7201:filecoin.solstice.weir.storage
    struct WeirStorage {
        // Gate state mirroring filecoin-project/solstice GateParams
        uint64 gateSteps;
        uint64 lastCheckedQuarter;
        uint64 pendingWeightUntil;
        // Weir configuration
        uint64 maxAutoSlots;
        uint64 carveoutWeight;     // 0 for Regime A, e.g. 4e16 (4pp) for Regime B
        uint64 rhoBps;             // Share of burn residual usable (e.g. 8000 = 80%)
        uint64 burnMultipleBps;    // k <= 8500 (0.85) -> anti-wash-trading cap
        uint64 bootstrapBps;       // <= 4000 (0.40) -> bounded cold-start allowance
        uint64 deltaMax;           // Max weight change per reweight (e.g. 2.5e16)
        uint64 streamCap;          // Per-stream cap (e.g. 10e16)
        uint64 immunityEpochs;     // Default 1 quarter
        uint64 rampEpochs;         // Linear ramp duration
        uint256 periodIssuance;    // Calibrated FIL emitted per reweight period (in wei)
        uint256 minBurn;
        uint256 maxBurn;
        uint256 bondRequired;
        uint256 lastRegBurn;
        uint64 lastRegEpoch;
        uint64 nextStreamId;
        uint64[] activeAutoIds;
        mapping(uint64 => AutoStream) autoStreams;
        LockPosition[] locks;
    }

    MockF02RewardActor public immutable f02;
    address public immutable owner1;
    address public immutable owner2;
    uint64 public immutable holdEpochs;
    uint64 public immutable activationEpoch;
    uint64 public immutable epochsPerQuarter;

    error NotOwner();
    error PendingWeightWrite();
    error StepsComplete();
    error GateBlackoutActive();
    error InsufficientPayment(uint256 sent, uint256 required);
    error AllSlotsImmune();
    error StreamNotActive(uint64 id);
    error FlashLockRejected(uint64 duration, uint64 minRequired);
    error LockNotMatured();
    error AlreadyWithdrawn();
    error TransferFailed();

    event AutoStreamOpened(uint64 indexed id, address indexed creator, address vault, uint256 burnPaid, uint256 bond);
    event AutoStreamPruned(uint64 indexed id, bool slashed);
    event AutoReweightQueued(uint64 indexed effectiveEpoch, uint256 budget, uint256 streamCount);
    event QuarterlyGateChecked(uint64 indexed quarter, bool passed, uint64 steps);
    event EmergencyVeto(address indexed owner);

    modifier anyOwner() {
        if (msg.sender != owner1 && msg.sender != owner2) revert NotOwner();
        _;
    }

    constructor(
        MockF02RewardActor _f02,
        address _owner1,
        address _owner2,
        uint64 _holdEpochs,
        uint64 _activationEpoch,
        uint64 _epochsPerQuarter,
        uint64 _carveoutWeight
    ) {
        f02 = _f02;
        owner1 = _owner1;
        owner2 = _owner2;
        holdEpochs = _holdEpochs;
        activationEpoch = _activationEpoch;
        epochsPerQuarter = _epochsPerQuarter;

        WeirStorage storage ws = _getStorage();
        ws.maxAutoSlots = 4;
        ws.carveoutWeight = _carveoutWeight;
        ws.rhoBps = 8_000;
        ws.burnMultipleBps = 8_500;
        ws.bootstrapBps = 4_000;
        ws.deltaMax = 25e15; // 2.5pp
        ws.streamCap = 10e16; // 10pp
        ws.immunityEpochs = _epochsPerQuarter;
        ws.rampEpochs = 2 * _holdEpochs; // 14 days
        ws.periodIssuance = 767_123 ether; // ~20M FIL/yr over 14-day period
        ws.minBurn = 500 ether;
        ws.maxBurn = 50_000 ether;
        ws.bondRequired = 1_000 ether;
        ws.lastRegBurn = 500 ether;
        ws.lastRegEpoch = 0;
        ws.nextStreamId = WeirConstants.AUTO_STREAM_ID_START;
    }

    function _getStorage() private pure returns (WeirStorage storage ws) {
        bytes32 slot = WEIR_STORAGE_SLOT;
        assembly {
            ws.slot := slot
        }
    }

    // --- Pure Mathematical Primitives (Single Source of Truth for Halmos Symbolic Proofs) ---

    function computeSafeAutoBudget(uint64 w1, uint64 w2, uint64 steps, uint64 carveout, uint64 rhoBps)
        public
        pure
        returns (uint64 budget, uint64 w2Reserved)
    {
        uint64 w2Cap = carveout >= WeirConstants.W2_CAP ? 0 : WeirConstants.W2_CAP - carveout;
        w2Reserved = w2;
        if (steps < WeirConstants.GATE_STEPS && w2 < w2Cap) {
            uint64 baseOrCurr = w2 > WeirConstants.W2_BASE ? w2 : WeirConstants.W2_BASE;
            w2Reserved = baseOrCurr + WeirConstants.W2_STEP;
            if (w2Reserved > w2Cap) w2Reserved = w2Cap;
        }
        if (uint256(w1) + uint256(w2Reserved) >= WeirConstants.DENOM) {
            return (0, w2Reserved);
        }
        uint64 headroom = WeirConstants.DENOM - w1 - w2Reserved;
        if (rhoBps >= 10_000) {
            budget = headroom;
        } else {
            unchecked {
                budget = uint64((uint256(headroom) * uint256(rhoBps)) / 10_000);
            }
        }
        if (carveout > 0 && budget < carveout) {
            budget = headroom < carveout ? headroom : carveout;
        }
    }

    function scaleFourWeightsToBudget(uint64 w0, uint64 w1, uint64 w2, uint64 w3, uint64 budget)
        public
        pure
        returns (uint64 s0, uint64 s1, uint64 s2, uint64 s3)
    {
        unchecked {
            uint256 sumW = uint256(w0) + uint256(w1) + uint256(w2) + uint256(w3);
            if (sumW <= budget || sumW == 0) {
                return (w0, w1, w2, w3);
            }
            // uint64 * uint64 < 2^128 << 2^256 and sumW > budget >= 0; explicit remaining-budget
            // cap provides defense-in-depth and discharges Z3 QF_BV sum bounds across full 1e18 space.
            uint64 rem = budget;
            s0 = uint64((uint256(w0) * uint256(budget)) / sumW);
            if (s0 > rem) s0 = rem;
            rem -= s0;
            s1 = uint64((uint256(w1) * uint256(budget)) / sumW);
            if (s1 > rem) s1 = rem;
            rem -= s1;
            s2 = uint64((uint256(w2) * uint256(budget)) / sumW);
            if (s2 > rem) s2 = rem;
            rem -= s2;
            s3 = uint64((uint256(w3) * uint256(budget)) / sumW);
            if (s3 > rem) s3 = rem;
        }
    }

    function buildClampedRampRecord(uint64 curr, uint64 tgt, uint64 eff, uint64 rampLen)
        public
        pure
        returns (WeightRecord memory)
    {
        if (tgt == curr || rampLen == 0) {
            return WeightRecord({vStart: tgt, slope: 0, tStart: int64(eff), floor: tgt, cap: tgt});
        }
        int256 diff = int256(uint256(tgt)) - int256(uint256(curr));
        int64 slope = int64(diff / int256(uint256(rampLen)));
        if (slope == 0) slope = diff > 0 ? int64(1) : int64(-1);
        return WeightRecord({
            vStart: curr,
            slope: slope,
            tStart: int64(eff),
            floor: curr < tgt ? curr : tgt,
            cap: curr > tgt ? curr : tgt
        });
    }

    function isGateBlackoutAt(
        uint64 nowEp,
        uint64 actEp,
        uint64 qEpochs,
        uint64 hold,
        uint64 lastCheckedQ,
        uint64 steps
    ) public pure returns (bool) {
        if (steps >= WeirConstants.GATE_STEPS) return false;
        uint64 q = nowEp < actEp ? 1 : ((nowEp - actEp) / qEpochs) + 1;
        if (q - 1 > lastCheckedQ) return true;
        uint64 nextQStart = actEp + q * qEpochs;
        return nowEp >= nextQStart - hold;
    }

    function computeDecayedBurn(uint256 lastBurn, uint256 elapsed, uint256 halflife, uint256 minB, uint256 maxB)
        public
        pure
        returns (uint256)
    {
        if (elapsed == 0 || halflife == 0) {
            if (lastBurn < minB) return minB;
            if (lastBurn > maxB) return maxB;
            return lastBurn;
        }
        uint256 halvings = elapsed / halflife;
        if (halvings >= 20) return minB;
        uint256 decayed = lastBurn >> halvings;
        uint256 rem = elapsed % halflife;
        decayed = decayed - ((decayed / 2) * rem) / halflife;
        if (decayed < minB) return minB;
        if (decayed > maxB) return maxB;
        return decayed;
    }

    // --- Dynamic Registration Burn ---

    function currentRegistrationBurn() public view returns (uint256) {
        WeirStorage storage ws = _getStorage();
        uint64 nowEp = uint64(block.number);
        uint256 elapsed = (ws.lastRegEpoch == 0 || nowEp <= ws.lastRegEpoch) ? 0 : nowEp - ws.lastRegEpoch;
        return computeDecayedBurn(ws.lastRegBurn, elapsed, 2 * holdEpochs, ws.minBurn, ws.maxBurn);
    }

    // --- Gate & Blackout Helpers ---

    function currentQuarter() public view returns (uint64) {
        uint64 nowEp = uint64(block.number);
        if (nowEp < activationEpoch) return 1;
        return ((nowEp - activationEpoch) / epochsPerQuarter) + 1;
    }

    function inGateBlackout() public view returns (bool) {
        WeirStorage storage ws = _getStorage();
        return isGateBlackoutAt(
            uint64(block.number), activationEpoch, epochsPerQuarter, holdEpochs, ws.lastCheckedQuarter, ws.gateSteps
        );
    }

    function availableAutoBudget() public view returns (uint64) {
        WeirStorage storage ws = _getStorage();
        int64 ep = int64(uint64(block.number));
        uint64 w1 = f02.getStreamWeightAt(WeirConstants.CONSENSUS_ID, ep);
        uint64 w2 = f02.getStreamWeightAt(WeirConstants.SERVICE_ID, ep);
        (uint64 budget,) = computeSafeAutoBudget(w1, w2, ws.gateSteps, ws.carveoutWeight, ws.rhoBps);
        return budget;
    }

    // --- Permissionless Stream Opening & Pruning ---

    function openAutoStream(address beneficiary) external payable returns (uint64 sid) {
        f02.applyDue();
        WeirStorage storage ws = _getStorage();
        uint256 reqBurn = currentRegistrationBurn();
        uint256 totalReq = reqBurn + ws.bondRequired;
        if (msg.value < totalReq) revert InsufficientPayment(msg.value, totalReq);

        // Enforce K <= maxAutoSlots with immunity-protected lowest-score pruning
        if (ws.activeAutoIds.length >= ws.maxAutoSlots) {
            (bool found, uint64 victimId) = _findPrunableStream();
            if (!found) revert AllSlotsImmune();
            _pruneStream(victimId, false);
        }

        sid = ws.nextStreamId++;
        uint64 actEp = uint64(block.number) + holdEpochs;
        AutoStreamVault vault = new AutoStreamVault(sid, address(this), beneficiary);

        Share[] memory shares = new Share[](1);
        shares[0] = Share({recipient: address(vault), share: WeirConstants.DENOM});
        WeightRecord memory zeroRec = WeightRecord({vStart: 0, slope: 0, tStart: int64(actEp), floor: 0, cap: 0});
        f02.registerStream(sid, zeroRec, shares, actEp);

        // Burn dynamic fee to BURN_SINK; keep slashable bond in contract; refund any excess
        (bool okBurn,) = BURN_SINK.call{value: reqBurn}("");
        if (!okBurn) revert TransferFailed();
        uint256 excess = msg.value - totalReq;
        if (excess > 0) {
            (bool okRef,) = payable(msg.sender).call{value: excess}("");
            if (!okRef) revert TransferFailed();
        }

        uint256 nextBurn = reqBurn * 2;
        ws.lastRegBurn = nextBurn > ws.maxBurn ? ws.maxBurn : nextBurn;
        ws.lastRegEpoch = uint64(block.number);

        ws.autoStreams[sid] = AutoStream({
            active: true,
            id: sid,
            creator: msg.sender,
            vault: address(vault),
            openedEpoch: uint64(block.number),
            activationEpoch: actEp,
            initBurn: reqBurn,
            bond: ws.bondRequired,
            eligibleLocked: 0,
            periodNetFlow: 0,
            flooredFlowEma: 0,
            periodFeeBurn: 0,
            burnEma: 0,
            bootstrapUsed: 0,
            agePeriods: 0
        });
        ws.activeAutoIds.push(sid);
        emit AutoStreamOpened(sid, msg.sender, address(vault), reqBurn, ws.bondRequired);
    }

    function _findPrunableStream() internal view returns (bool found, uint64 victimId) {
        WeirStorage storage ws = _getStorage();
        uint64 nowEp = uint64(block.number);
        uint256 bestBurn = type(uint256).max;
        uint256 bestLock = type(uint256).max;
        for (uint256 i = 0; i < ws.activeAutoIds.length; i++) {
            AutoStream storage st = ws.autoStreams[ws.activeAutoIds[i]];
            if (nowEp >= st.activationEpoch + ws.immunityEpochs) {
                if (!found || st.burnEma < bestBurn || (st.burnEma == bestBurn && st.eligibleLocked < bestLock)) {
                    found = true;
                    victimId = st.id;
                    bestBurn = st.burnEma;
                    bestLock = st.eligibleLocked;
                }
            }
        }
    }

    function _pruneStream(uint64 sid, bool slash) internal {
        WeirStorage storage ws = _getStorage();
        AutoStream storage st = ws.autoStreams[sid];
        if (!st.active) revert StreamNotActive(sid);
        st.active = false;

        for (uint256 i = 0; i < ws.activeAutoIds.length; i++) {
            if (ws.activeAutoIds[i] == sid) {
                ws.activeAutoIds[i] = ws.activeAutoIds[ws.activeAutoIds.length - 1];
                ws.activeAutoIds.pop();
                break;
            }
        }

        uint256 bond = st.bond;
        st.bond = 0;
        if (bond > 0) {
            address payable dest = slash ? BURN_SINK : payable(st.creator);
            (bool ok,) = dest.call{value: bond}("");
            if (!ok) revert TransferFailed();
        }
        f02.removeStream(sid);
        emit AutoStreamPruned(sid, slash);
    }

    // --- Time-Locked Staking & Verified Fee Burns ---

    function lockForStream(uint64 sid, uint64 durationEpochs) external payable returns (uint256 posId) {
        WeirStorage storage ws = _getStorage();
        AutoStream storage st = ws.autoStreams[sid];
        if (!st.active) revert StreamNotActive(sid);
        uint64 minLock = 2 * holdEpochs;
        if (durationEpochs < minLock) revert FlashLockRejected(durationEpochs, minLock);
        require(msg.value > 0, "zero lock");

        uint256 multBps = (uint256(durationEpochs) * 10_000) / minLock;
        if (multBps > 20_000) multBps = 20_000; // Cap duration bonus at 2.0x
        uint256 weighted = (msg.value * multBps) / 10_000;

        posId = ws.locks.length;
        ws.locks.push(
            LockPosition({
                locker: msg.sender,
                streamId: sid,
                amount: msg.value,
                unlockEpoch: uint64(block.number) + durationEpochs,
                weightedAmount: weighted,
                withdrawn: false
            })
        );
        st.eligibleLocked += weighted;
        st.periodNetFlow += int256(weighted);
    }

    function unlockPosition(uint256 posId) external {
        WeirStorage storage ws = _getStorage();
        LockPosition storage pos = ws.locks[posId];
        if (pos.withdrawn) revert AlreadyWithdrawn();
        if (uint64(block.number) < pos.unlockEpoch) revert LockNotMatured();
        require(msg.sender == pos.locker, "not locker");

        pos.withdrawn = true;
        AutoStream storage st = ws.autoStreams[pos.streamId];
        st.eligibleLocked = st.eligibleLocked > pos.weightedAmount ? st.eligibleLocked - pos.weightedAmount : 0;
        st.periodNetFlow -= int256(pos.weightedAmount);

        (bool ok,) = payable(pos.locker).call{value: pos.amount}("");
        if (!ok) revert TransferFailed();
    }

    function burnForStream(uint64 sid) external payable {
        WeirStorage storage ws = _getStorage();
        AutoStream storage st = ws.autoStreams[sid];
        if (!st.active) revert StreamNotActive(sid);
        require(msg.value > 0, "zero burn");
        st.periodFeeBurn += msg.value;
        (bool ok,) = BURN_SINK.call{value: msg.value}("");
        if (!ok) revert TransferFailed();
    }

    // --- Reweight Execution (Strictly Cancellable SetWeightRecords + Blackout Guard) ---

    function executeAutoReweight() external {
        f02.applyDue();
        WeirStorage storage ws = _getStorage();
        if (inGateBlackout()) revert GateBlackoutActive();
        if (uint64(block.number) < ws.pendingWeightUntil) revert PendingWeightWrite();

        // Gather live active auto-streams already activated in f02, sorted ascending by id
        uint256 liveCount = 0;
        uint64[] memory ids = new uint64[](ws.activeAutoIds.length);
        for (uint256 i = 0; i < ws.activeAutoIds.length; i++) {
            uint64 sid = ws.activeAutoIds[i];
            if (uint64(block.number) >= ws.autoStreams[sid].activationEpoch) {
                ids[liveCount++] = sid;
            }
        }
        if (liveCount == 0) return;

        // Insertion sort ascending (liveCount <= 4) so f02 strictly-ascending check always passes
        for (uint256 i = 1; i < liveCount; i++) {
            uint64 key = ids[i];
            uint256 j = i;
            while (j > 0 && ids[j - 1] > key) {
                ids[j] = ids[j - 1];
                j--;
            }
            ids[j] = key;
        }

        uint64 budget = availableAutoBudget();
        uint256[] memory lockScores = new uint256[](liveCount);
        uint256 totalLockScore = 25_000 ether; // Virtual sink preventing trivial lock monopoly

        for (uint256 i = 0; i < liveCount; i++) {
            AutoStream storage st = ws.autoStreams[ids[i]];
            // Zero-floored EMA (alpha = 0.25) solving Bittensor Spec 440 negative death spiral
            int256 nextFlow = (int256(st.flooredFlowEma) * 75 + st.periodNetFlow * 25) / 100;
            st.flooredFlowEma = nextFlow > 0 ? uint256(nextFlow) : 0;
            // Stock retention beta = 0.15
            lockScores[i] = st.flooredFlowEma + (st.eligibleLocked * 15) / 100;
            totalLockScore += lockScores[i];
            // Verified fee-burn EMA (alpha = 0.35)
            st.burnEma = (st.burnEma * 65 + st.periodFeeBurn * 35) / 100;
        }

        uint64 perStreamCap = ws.streamCap;
        if (liveCount >= 2 && budget / 2 < perStreamCap) {
            perStreamCap = budget / 2;
        }

        uint64 eff = uint64(block.number) + holdEpochs;
        uint64[] memory targets = new uint64[](liveCount);
        uint256 sumTargets = 0;

        for (uint256 i = 0; i < liveCount; i++) {
            AutoStream storage st = ws.autoStreams[ids[i]];
            uint64 wLock = uint64((uint256(budget) * lockScores[i]) / totalLockScore);

            // Bounded bootstrap allowance during immunity only (total <= 40% of initial reg burn)
            uint256 maxBoot = (st.initBurn * ws.bootstrapBps) / 10_000;
            uint256 remBoot = maxBoot > st.bootstrapUsed ? maxBoot - st.bootstrapUsed : 0;
            uint256 periodBoot = 0;
            if (st.agePeriods < 6 && remBoot > 0 && st.eligibleLocked > 0) {
                uint256 slice = ((2 * maxBoot) / 6 * (6 - st.agePeriods)) / 6;
                periodBoot = slice < remBoot ? slice : remBoot;
            }

            uint256 maxFil = (st.burnEma * ws.burnMultipleBps) / 10_000 + periodBoot;
            uint256 wBurnWide = (maxFil * WeirConstants.DENOM) / ws.periodIssuance;
            uint64 wBurnCap = wBurnWide > WeirConstants.DENOM ? WeirConstants.DENOM : uint64(wBurnWide);

            uint64 raw = wLock < wBurnCap ? wLock : wBurnCap;
            if (raw > perStreamCap) raw = perStreamCap;

            // Clamp rate of change to +- deltaMax
            uint64 curr = f02.getStreamWeightAt(ids[i], int64(eff));
            uint64 lo = curr > ws.deltaMax ? curr - ws.deltaMax : 0;
            uint64 hi = curr + ws.deltaMax;
            uint64 clamped = raw < lo ? lo : (raw > hi ? hi : raw);

            targets[i] = clamped;
            sumTargets += clamped;
        }

        // Exact integer floor scaling with defense-in-depth remaining budget cap guaranteeing sum(targets) <= budget
        if (sumTargets > budget && sumTargets > 0) {
            uint64 rem = budget;
            for (uint256 i = 0; i < liveCount; i++) {
                uint64 scaled = uint64((uint256(targets[i]) * uint256(budget)) / sumTargets);
                if (scaled > rem) scaled = rem;
                targets[i] = scaled;
                rem -= scaled;
            }
        }

        WeightRecordUpdate[] memory updates = new WeightRecordUpdate[](liveCount);
        for (uint256 i = 0; i < liveCount; i++) {
            AutoStream storage st = ws.autoStreams[ids[i]];
            uint64 curr = f02.getStreamWeightAt(ids[i], int64(eff));
            uint64 tgt = targets[i];

            // Track consumed bootstrap
            uint256 emitted = (uint256(tgt) * ws.periodIssuance) / WeirConstants.DENOM;
            uint256 burnBacked = (st.burnEma * ws.burnMultipleBps) / 10_000;
            if (emitted > burnBacked) {
                st.bootstrapUsed += emitted - burnBacked;
            }
            st.agePeriods += 1;
            st.periodNetFlow = 0;
            st.periodFeeBurn = 0;

            WeightRecord memory rec = buildClampedRampRecord(curr, tgt, eff, ws.rampEpochs);
            updates[i] = WeightRecordUpdate({id: ids[i], record: rec});
        }

        f02.setWeightRecords(updates);
        ws.pendingWeightUntil = eff;
        emit AutoReweightQueued(eff, budget, liveCount);
    }

    // --- FIP-0118 Volume Gate & Unilateral Multisig Veto ---

    function quarterlyGateCheck(bool passed) external {
        f02.applyDue();
        WeirStorage storage ws = _getStorage();
        if (uint64(block.number) < ws.pendingWeightUntil) revert PendingWeightWrite();
        if (ws.gateSteps >= WeirConstants.GATE_STEPS) revert StepsComplete();

        uint64 quarter = ++ws.lastCheckedQuarter;
        if (passed) {
            uint64 nextW2 = (ws.gateSteps + 3) * WeirConstants.W2_STEP;
            uint64 cap = WeirConstants.W2_CAP - ws.carveoutWeight;
            if (nextW2 > cap) nextW2 = cap;
            ws.gateSteps++;

            WeightRecordUpdate[] memory updates = new WeightRecordUpdate[](1);
            updates[0] = WeightRecordUpdate({
                id: WeirConstants.SERVICE_ID,
                record: WeightRecord({
                    vStart: nextW2,
                    slope: 0,
                    tStart: int64(uint64(block.number) + holdEpochs),
                    floor: nextW2,
                    cap: nextW2
                })
            });
            f02.stepWeightRecords(updates);
        }
        emit QuarterlyGateChecked(quarter, passed, ws.gateSteps);
    }

    /// @notice Either multisig owner can unilaterally veto any pending auto-stream reweight during HOLD.
    function cancelPendingWeight() external anyOwner {
        f02.cancelPendingWeight(PendingOp.SET_WEIGHT);
        _getStorage().pendingWeightUntil = 0;
        emit EmergencyVeto(msg.sender);
    }

    /// @notice Emergency governance slash and removal of an abusive automatic stream.
    function emergencySlashStream(uint64 sid) external anyOwner {
        _pruneStream(sid, true);
    }

    // --- Views ---

    function getAutoStream(uint64 sid) external view returns (AutoStream memory) {
        return _getStorage().autoStreams[sid];
    }

    function activeAutoCount() external view returns (uint256) {
        return _getStorage().activeAutoIds.length;
    }

    function gateSteps() external view returns (uint64) {
        return _getStorage().gateSteps;
    }

    function lastCheckedQuarter() external view returns (uint64) {
        return _getStorage().lastCheckedQuarter;
    }

    function pendingWeightUntil() external view returns (uint64) {
        return _getStorage().pendingWeightUntil;
    }
}
