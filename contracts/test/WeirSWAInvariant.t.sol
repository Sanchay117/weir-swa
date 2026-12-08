// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {MockF02RewardActor} from "../src/MockF02RewardActor.sol";
import {WeirSWA} from "../src/WeirSWA.sol";
import {WeightRecord, WeirConstants} from "../src/WeirTypes.sol";

contract WeirHandler is Test {
    MockF02RewardActor public f02;
    WeirSWA public swa;
    address public owner1;
    uint64[] public openedIds;
    uint256 public gateChecksPassed;
    uint256 public gateChecksBlocked;

    constructor(MockF02RewardActor _f02, WeirSWA _swa, address _owner1) {
        f02 = _f02;
        swa = _swa;
        owner1 = _owner1;
        vm.deal(address(this), 100_000_000 ether);
    }

    receive() external payable {}

    function action_openStream(uint256 seed) external {
        uint256 req = swa.currentRegistrationBurn() + 1_000 ether;
        if (address(this).balance < req) return;
        try swa.openAutoStream{value: req}(address(this)) returns (uint64 sid) {
            openedIds.push(sid);
        } catch {}
        seed;
    }

    function action_lock(uint256 idxSeed, uint256 amtSeed, uint64 durSeed) external {
        if (openedIds.length == 0) return;
        uint64 sid = openedIds[idxSeed % openedIds.length];
        uint256 amt = bound(amtSeed, 1_000 ether, 250_000 ether);
        uint64 dur = uint64(bound(durSeed, 2 * swa.holdEpochs(), 10 * swa.holdEpochs()));
        try swa.lockForStream{value: amt}(sid, dur) {} catch {}
    }

    function action_burn(uint256 idxSeed, uint256 amtSeed) external {
        if (openedIds.length == 0) return;
        uint64 sid = openedIds[idxSeed % openedIds.length];
        uint256 amt = bound(amtSeed, 100 ether, 30_000 ether);
        try swa.burnForStream{value: amt}(sid) {} catch {}
    }

    function action_reweight() external {
        try swa.executeAutoReweight() {} catch {}
    }

    function action_advanceAndGate(uint64 epochsSeed, bool passGate) external {
        uint64 jump = uint64(bound(epochsSeed, 2_880, 60_000));
        vm.roll(block.number + jump);
        f02.applyDue();
        f02.simulateAccrual{value: 500 ether}();

        // Drain any tombstones immediately via permissionless claim
        for (uint256 i = 0; i < openedIds.length; i++) {
            try f02.claim(openedIds[i]) {} catch {}
        }

        // If a finished quarter is ready for gate check, verify it is NEVER blocked by PendingWeightWrite!
        uint64 q = swa.currentQuarter();
        if (q - 1 > swa.lastCheckedQuarter() && swa.gateSteps() < WeirConstants.GATE_STEPS) {
            try swa.quarterlyGateCheck(passGate) {
                gateChecksPassed++;
            } catch (bytes memory err) {
                if (bytes4(err) == WeirSWA.PendingWeightWrite.selector) {
                    gateChecksBlocked++;
                }
            }
        }
    }

    function action_veto() external {
        if (f02.hasPendingSetWeight()) {
            vm.prank(owner1);
            try swa.cancelPendingWeight() {} catch {}
        }
    }
}

contract WeirSWAInvariantTest is Test {
    uint64 internal constant HOLD = 20_160;
    uint64 internal constant Q_EPOCHS = 262_974;
    uint64 internal constant ACT_EPOCH = 6_470_280;
    int64 internal constant W1_SLOPE = -190_132_864_846;

    MockF02RewardActor internal f02;
    WeirSWA internal swa;
    WeirHandler internal handler;

    function setUp() public {
        vm.roll(ACT_EPOCH);
        address o1 = makeAddr("o1");
        address o2 = makeAddr("o2");
        f02 = new MockF02RewardActor(HOLD);
        swa = new WeirSWA(f02, o1, o2, HOLD, ACT_EPOCH, Q_EPOCHS, 4e16);
        f02.setSWA(address(swa));

        f02.initGenesisStream(
            WeirConstants.CONSENSUS_ID,
            WeightRecord(95e16, W1_SLOPE, int64(ACT_EPOCH), 50e16, 95e16),
            false,
            address(0)
        );
        f02.initGenesisStream(
            WeirConstants.SERVICE_ID,
            WeightRecord(5e16, 0, int64(ACT_EPOCH), 5e16, 5e16),
            true,
            makeAddr("sraVault")
        );

        vm.roll(ACT_EPOCH + Q_EPOCHS + 100);
        swa.quarterlyGateCheck(false);

        handler = new WeirHandler(f02, swa, o1);
        targetContract(address(handler));
    }

    /// @notice Hard f02 invariant: sum of weights never exceeds 1e18 at any breakpoint now or in future.
    function invariant_sumWeightsNeverExceedsDenomAtAnyBreakpoint() public view {
        assertTrue(f02.verifyCurrentEnvelope(int64(uint64(block.number))));
    }

    /// @notice Hard f02 invariant: total active streams never exceeds MAX_STREAMS (8).
    function invariant_activeStreamsNeverExceedsEight() public view {
        assertLe(f02.activeStreamCount(), WeirConstants.MAX_STREAMS);
    }

    /// @notice Weir invariant: active automatic streams never exceed maxAutoSlots (4), preserving FIP headroom.
    function invariant_autoStreamsNeverExceedsFour() public view {
        assertLe(swa.activeAutoCount(), 4);
    }

    /// @notice Gate non-interference invariant: quarterlyGateCheck is NEVER blocked by PendingWeightWrite.
    function invariant_gateNeverBlockedByAutoReweight() public view {
        assertEq(handler.gateChecksBlocked(), 0);
    }

    /// @notice Tombstone safety invariant: tombstone rows stay strictly below MAX_TOMBSTONE_ROWS (256).
    function invariant_tombstoneRowsAlwaysSafe() public view {
        assertLe(f02.tombstoneRowsUsed(), WeirConstants.MAX_TOMBSTONE_ROWS);
    }
}
