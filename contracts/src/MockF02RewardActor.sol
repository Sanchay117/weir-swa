// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {PendingOp, Share, WeightRecord, WeightRecordUpdate, WeirConstants} from "./WeirTypes.sol";

/// @title MockF02RewardActor
/// @notice Faithful on-chain mock of Filecoin's builtin f02 reward actor stream rules.
/// @dev Enforces MAX_STREAMS=8, exact multi-breakpoint sum(weights) <= 1e18 envelope checks,
///      7-day HOLD queue, uncancellable StepWeightRecords, and 256-row tombstone reservation.
contract MockF02RewardActor {
    struct StreamState {
        bool exists;
        bool explicitDist;
        WeightRecord record;
        address recipient; // Single primary recipient for simplified mock accounting
        uint256 accrued;
    }

    struct TombstoneState {
        bool exists;
        address recipient;
        uint256 payableAmount;
        uint256 reservedRows;
    }

    struct PendingWeightBatch {
        bool exists;
        uint64 effectiveEpoch;
        WeightRecordUpdate[] updates;
    }

    struct PendingRegister {
        bool exists;
        uint64 effectiveEpoch;
        WeightRecord record;
        address recipient;
    }

    struct PendingRemove {
        bool exists;
        uint64 effectiveEpoch;
    }

    address public swa;
    uint64 public immutable holdEpochs;

    uint64[] public activeStreamIds;
    mapping(uint64 => StreamState) public streams;
    mapping(uint64 => TombstoneState) public tombstones;
    uint256 public tombstoneRowsUsed;

    PendingWeightBatch internal pendingSetWeight;
    PendingWeightBatch internal pendingStepWeight;
    mapping(uint64 => PendingRegister) public pendingRegisters;
    uint64[] public pendingRegisterIds;
    mapping(uint64 => PendingRemove) public pendingRemoves;
    uint64[] public pendingRemoveIds;

    error OnlySWA();
    error InvalidWeightRecord();
    error ScheduleExceedsDenom(uint256 maxSum, int64 worstEpoch);
    error MaxStreamsReached();
    error StreamUnavailable(uint64 id);
    error UnknownStream(uint64 id);
    error PendingSlotOccupied();
    error StepWeightUncancellable();
    error NoPendingOp();
    error MaxTombstoneRowsExceeded();
    error ClaimSendFailed(address recipient);
    error InvalidActivationEpoch();
    error InvalidShares();

    modifier onlySWA() {
        if (msg.sender != swa) revert OnlySWA();
        _;
    }

    constructor(uint64 _holdEpochs) {
        holdEpochs = _holdEpochs;
    }

    function setSWA(address _swa) external {
        require(swa == address(0), "SWA already set");
        swa = _swa;
    }

    function initGenesisStream(uint64 id, WeightRecord calldata rec, bool explicitDist, address recipient) external {
        _validateRecord(rec);
        require(!streams[id].exists && id != 0, "bad genesis");
        streams[id] = StreamState({
            exists: true,
            explicitDist: explicitDist,
            record: rec,
            recipient: recipient,
            accrued: 0
        });
        activeStreamIds.push(id);
        _checkEnvelopeAt(int64(uint64(block.number)), new WeightRecordUpdate[](0), 0, rec, false);
    }

    // --- Pure exact f02 evaluation & breakpoint envelope checker ---

    function evaluateRecord(WeightRecord memory r, int64 epoch) public pure returns (uint64) {
        int128 delta = int128(epoch) - int128(r.tStart);
        int128 val = int128(uint128(r.vStart)) + int128(r.slope) * delta;
        if (val > int128(uint128(r.cap))) return r.cap;
        if (val < int128(uint128(r.floor))) return r.floor;
        return uint64(uint128(val));
    }

    function asymptoticWeight(WeightRecord memory r) public pure returns (uint64) {
        if (r.slope > 0) return r.cap;
        if (r.slope < 0) return r.floor;
        return r.vStart;
    }

    function _validateRecord(WeightRecord memory r) internal pure {
        if (r.floor > r.vStart || r.vStart > r.cap || r.cap > WeirConstants.DENOM) {
            revert InvalidWeightRecord();
        }
    }

    function _checkEnvelopeAt(
        int64 fromEpoch,
        WeightRecordUpdate[] memory overrides,
        uint64 extraId,
        WeightRecord memory extraRec,
        bool hasExtra
    ) internal view {
        uint256 n = activeStreamIds.length + (hasExtra ? 1 : 0);
        WeightRecord[] memory recs = new WeightRecord[](n);

        for (uint256 i = 0; i < activeStreamIds.length; i++) {
            uint64 sid = activeStreamIds[i];
            WeightRecord memory rec = streams[sid].record;
            for (uint256 j = 0; j < overrides.length; j++) {
                if (overrides[j].id == sid) {
                    rec = overrides[j].record;
                    break;
                }
            }
            _validateRecord(rec);
            recs[i] = rec;
        }
        if (hasExtra) {
            _validateRecord(extraRec);
            recs[activeStreamIds.length] = extraRec;
        }

        // Check fromEpoch, every record's tStart, floor/cap crossings (-1, 0, +1), and asymptotic infinity
        _assertSumAt(recs, fromEpoch);
        for (uint256 i = 0; i < n; i++) {
            WeightRecord memory r = recs[i];
            if (r.tStart >= fromEpoch) _assertSumAt(recs, r.tStart);
            if (r.slope != 0) {
                _checkCrossing(recs, r, r.floor, fromEpoch);
                _checkCrossing(recs, r, r.cap, fromEpoch);
            }
        }

        uint256 asymSum = 0;
        for (uint256 i = 0; i < n; i++) {
            asymSum += asymptoticWeight(recs[i]);
        }
        if (asymSum > WeirConstants.DENOM) {
            revert ScheduleExceedsDenom(asymSum, type(int64).max);
        }
        // Silence unused parameter warning when extraId is only informational
        extraId;
    }

    function _checkCrossing(WeightRecord[] memory recs, WeightRecord memory r, uint64 bound, int64 fromEpoch)
        internal
        pure
    {
        int128 num = int128(uint128(bound)) - int128(uint128(r.vStart));
        int128 cross = int128(r.tStart) + (num / int128(r.slope));
        for (int128 off = -1; off <= 1; off++) {
            int128 cand = cross + off;
            if (cand >= int128(fromEpoch) && cand < int128(type(int64).max)) {
                _assertSumAt(recs, int64(cand));
            }
        }
    }

    function _assertSumAt(WeightRecord[] memory recs, int64 epoch) internal pure {
        uint256 total = 0;
        for (uint256 i = 0; i < recs.length; i++) {
            total += evaluateRecord(recs[i], epoch);
        }
        if (total > WeirConstants.DENOM) {
            revert ScheduleExceedsDenom(total, epoch);
        }
    }

    // --- SWA Queued Methods ---

    function registerStream(uint64 id, WeightRecord calldata rec, Share[] calldata shares, uint64 activationEpoch)
        external
        onlySWA
    {
        applyDue();
        if (activationEpoch < uint64(block.number) + holdEpochs) revert InvalidActivationEpoch();
        if (id == 0 || streams[id].exists || tombstones[id].exists || pendingRegisters[id].exists) {
            revert StreamUnavailable(id);
        }
        if (activeStreamIds.length + pendingRegisterIds.length >= WeirConstants.MAX_STREAMS) {
            revert MaxStreamsReached();
        }
        if (shares.length != 1 || shares[0].share != WeirConstants.DENOM || shares[0].recipient == address(0)) {
            revert InvalidShares();
        }
        _checkEnvelopeAt(int64(activationEpoch), new WeightRecordUpdate[](0), id, rec, true);

        pendingRegisters[id] = PendingRegister({
            exists: true,
            effectiveEpoch: activationEpoch,
            record: rec,
            recipient: shares[0].recipient
        });
        pendingRegisterIds.push(id);
    }

    function removeStream(uint64 id) external onlySWA {
        applyDue();
        if (!streams[id].exists) revert UnknownStream(id);
        if (pendingRemoves[id].exists) revert PendingSlotOccupied();
        uint256 needed = WeirConstants.MAX_RECIPIENTS;
        if (tombstoneRowsUsed + (pendingRemoveIds.length + 1) * needed > WeirConstants.MAX_TOMBSTONE_ROWS) {
            revert MaxTombstoneRowsExceeded();
        }
        pendingRemoves[id] = PendingRemove({exists: true, effectiveEpoch: uint64(block.number) + holdEpochs});
        pendingRemoveIds.push(id);
    }

    function setWeightRecords(WeightRecordUpdate[] calldata updates) external onlySWA {
        applyDue();
        if (pendingSetWeight.exists) revert PendingSlotOccupied();
        uint64 eff = uint64(block.number) + holdEpochs;
        _validateBatchAndEnvelope(updates, eff);

        pendingSetWeight.exists = true;
        pendingSetWeight.effectiveEpoch = eff;
        delete pendingSetWeight.updates;
        for (uint256 i = 0; i < updates.length; i++) {
            pendingSetWeight.updates.push(updates[i]);
        }
    }

    function stepWeightRecords(WeightRecordUpdate[] calldata updates) external onlySWA {
        applyDue();
        if (pendingStepWeight.exists) revert PendingSlotOccupied();
        uint64 eff = uint64(block.number) + holdEpochs;
        _validateBatchAndEnvelope(updates, eff);

        pendingStepWeight.exists = true;
        pendingStepWeight.effectiveEpoch = eff;
        delete pendingStepWeight.updates;
        for (uint256 i = 0; i < updates.length; i++) {
            pendingStepWeight.updates.push(updates[i]);
        }
    }

    function cancelPendingWeight(PendingOp op) external onlySWA {
        if (op == PendingOp.STEP_WEIGHT) revert StepWeightUncancellable();
        if (op != PendingOp.SET_WEIGHT || !pendingSetWeight.exists) revert NoPendingOp();
        pendingSetWeight.exists = false;
        delete pendingSetWeight.updates;
    }

    function _validateBatchAndEnvelope(WeightRecordUpdate[] calldata updates, uint64 eff) internal view {
        require(updates.length > 0, "empty batch");
        WeightRecordUpdate[] memory mem = new WeightRecordUpdate[](updates.length);
        uint64 prev = 0;
        for (uint256 i = 0; i < updates.length; i++) {
            require(updates[i].id > prev, "not ascending");
            if (!streams[updates[i].id].exists) revert UnknownStream(updates[i].id);
            prev = updates[i].id;
            mem[i] = updates[i];
        }
        _checkEnvelopeAt(int64(eff), mem, 0, WeightRecord(0, 0, 0, 0, 0), false);
    }

    // --- Due Write Application, Accrual & Permissionless Claim ---

    function applyDue() public {
        uint64 nowEp = uint64(block.number);

        // 1. Apply due removals first so freed slots are visible
        for (uint256 i = 0; i < pendingRemoveIds.length;) {
            uint64 sid = pendingRemoveIds[i];
            PendingRemove memory pr = pendingRemoves[sid];
            if (pr.exists && pr.effectiveEpoch <= nowEp) {
                delete pendingRemoves[sid];
                pendingRemoveIds[i] = pendingRemoveIds[pendingRemoveIds.length - 1];
                pendingRemoveIds.pop();
                _executeRemove(sid);
            } else {
                i++;
            }
        }

        // 2. Apply due registrations
        for (uint256 i = 0; i < pendingRegisterIds.length;) {
            uint64 sid = pendingRegisterIds[i];
            PendingRegister memory reg = pendingRegisters[sid];
            if (reg.exists && reg.effectiveEpoch <= nowEp) {
                delete pendingRegisters[sid];
                pendingRegisterIds[i] = pendingRegisterIds[pendingRegisterIds.length - 1];
                pendingRegisterIds.pop();
                if (activeStreamIds.length >= WeirConstants.MAX_STREAMS) revert MaxStreamsReached();
                streams[sid] = StreamState({
                    exists: true,
                    explicitDist: true,
                    record: reg.record,
                    recipient: reg.recipient,
                    accrued: 0
                });
                activeStreamIds.push(sid);
            } else {
                i++;
            }
        }

        // 3. Apply due StepWeightRecords & SetWeightRecords
        if (pendingStepWeight.exists && pendingStepWeight.effectiveEpoch <= nowEp) {
            _applyWeightBatch(pendingStepWeight.updates, nowEp);
            pendingStepWeight.exists = false;
            delete pendingStepWeight.updates;
        }
        if (pendingSetWeight.exists && pendingSetWeight.effectiveEpoch <= nowEp) {
            _applyWeightBatch(pendingSetWeight.updates, nowEp);
            pendingSetWeight.exists = false;
            delete pendingSetWeight.updates;
        }
    }

    function _applyWeightBatch(WeightRecordUpdate[] storage batch, uint64 nowEp) internal {
        WeightRecordUpdate[] memory mem = new WeightRecordUpdate[](batch.length);
        for (uint256 i = 0; i < batch.length; i++) {
            mem[i] = batch[i];
        }
        _checkEnvelopeAt(int64(nowEp), mem, 0, WeightRecord(0, 0, 0, 0, 0), false);
        for (uint256 i = 0; i < mem.length; i++) {
            if (streams[mem[i].id].exists) {
                streams[mem[i].id].record = mem[i].record;
            }
        }
    }

    function _executeRemove(uint64 sid) internal {
        StreamState memory st = streams[sid];
        if (!st.exists) return;
        delete streams[sid];
        for (uint256 i = 0; i < activeStreamIds.length; i++) {
            if (activeStreamIds[i] == sid) {
                activeStreamIds[i] = activeStreamIds[activeStreamIds.length - 1];
                activeStreamIds.pop();
                break;
            }
        }
        if (st.explicitDist && st.accrued > 0) {
            uint256 rows = WeirConstants.MAX_RECIPIENTS;
            if (tombstoneRowsUsed + rows > WeirConstants.MAX_TOMBSTONE_ROWS) revert MaxTombstoneRowsExceeded();
            tombstones[sid] = TombstoneState({
                exists: true,
                recipient: st.recipient,
                payableAmount: st.accrued,
                reservedRows: rows
            });
            tombstoneRowsUsed += rows;
        }
    }

    /// @notice Simulate block reward funding and accrual to active explicit streams.
    function simulateAccrual() external payable {
        applyDue();
        uint256 reward = msg.value;
        int64 ep = int64(uint64(block.number));
        for (uint256 i = 0; i < activeStreamIds.length; i++) {
            uint64 sid = activeStreamIds[i];
            if (streams[sid].explicitDist) {
                uint64 w = evaluateRecord(streams[sid].record, ep);
                streams[sid].accrued += (reward * w) / WeirConstants.DENOM;
            }
        }
    }

    /// @notice Permissionless Claim draining a tombstone (or live stream) to its recipient.
    function claim(uint64 sid) external returns (uint256 amount) {
        applyDue();
        if (tombstones[sid].exists) {
            TombstoneState memory t = tombstones[sid];
            amount = t.payableAmount;
            delete tombstones[sid];
            tombstoneRowsUsed -= t.reservedRows;
            (bool ok,) = t.recipient.call{value: amount}("");
            if (!ok) revert ClaimSendFailed(t.recipient);
            return amount;
        }
        if (streams[sid].exists && streams[sid].explicitDist) {
            amount = streams[sid].accrued;
            streams[sid].accrued = 0;
            (bool ok,) = streams[sid].recipient.call{value: amount}("");
            if (!ok) revert ClaimSendFailed(streams[sid].recipient);
            return amount;
        }
        revert UnknownStream(sid);
    }

    // --- Views ---

    function activeStreamCount() external view returns (uint256) {
        return activeStreamIds.length;
    }

    function getStreamWeightAt(uint64 id, int64 epoch) external view returns (uint64) {
        if (!streams[id].exists) return 0;
        return evaluateRecord(streams[id].record, epoch);
    }

    function hasPendingSetWeight() external view returns (bool) {
        return pendingSetWeight.exists;
    }

    function verifyCurrentEnvelope(int64 fromEpoch) external view returns (bool) {
        _checkEnvelopeAt(fromEpoch, new WeightRecordUpdate[](0), 0, WeightRecord(0, 0, 0, 0, 0), false);
        return true;
    }
}
