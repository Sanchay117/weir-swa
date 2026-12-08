// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {AutoStreamVault} from "../src/AutoStreamVault.sol";
import {MockF02RewardActor} from "../src/MockF02RewardActor.sol";
import {WeirSWA} from "../src/WeirSWA.sol";
import {PendingOp, Share, WeightRecord, WeirConstants} from "../src/WeirTypes.sol";

contract RevertingRecipient {
    receive() external payable {
        revert("hostile revert");
    }
}

contract WeirSWATest is Test {
    uint64 internal constant HOLD = 20_160; // 7 days
    uint64 internal constant Q_EPOCHS = 262_974; // ~91.31 days
    uint64 internal constant ACT_EPOCH = 6_470_280;
    int64 internal constant W1_SLOPE = -190_132_864_846;

    MockF02RewardActor internal f02;
    WeirSWA internal swa;

    address internal owner1 = makeAddr("owner1");
    address internal owner2 = makeAddr("owner2");
    address internal alice = makeAddr("alice");
    address internal bob = makeAddr("bob");
    address internal attacker = makeAddr("attacker");

    function setUp() public {
        vm.roll(ACT_EPOCH);
        f02 = new MockF02RewardActor(HOLD);
        swa = new WeirSWA(f02, owner1, owner2, HOLD, ACT_EPOCH, Q_EPOCHS, 4e16); // Regime B: 4pp carve-out
        f02.setSWA(address(swa));

        // Bootstrap FIP-0118 genesis streams (id=1 Consensus ramp 95%->50%, id=2 Service 10%)
        f02.initGenesisStream(
            WeirConstants.CONSENSUS_ID,
            WeightRecord({
                vStart: 95e16,
                slope: W1_SLOPE,
                tStart: int64(ACT_EPOCH),
                floor: 50e16,
                cap: 95e16
            }),
            false,
            address(0)
        );
        f02.initGenesisStream(
            WeirConstants.SERVICE_ID,
            WeightRecord({
                vStart: 5e16,
                slope: 0,
                tStart: int64(ACT_EPOCH),
                floor: 5e16,
                cap: 5e16
            }),
            true,
            makeAddr("sraVault")
        );

        // Move into Q3 (after 2 checked quarters so burn residual headroom exists)
        vm.roll(ACT_EPOCH + Q_EPOCHS + 100);
        swa.quarterlyGateCheck(false);
        vm.roll(ACT_EPOCH + 2 * Q_EPOCHS + 100);
        swa.quarterlyGateCheck(false);

        vm.deal(alice, 2_000_000 ether);
        vm.deal(bob, 2_000_000 ether);
        vm.deal(attacker, 2_000_000 ether);
        vm.deal(address(this), 2_000_000 ether);
    }

    function test_dynamicBurnDoublesAndDecaysBackToFloor() public {
        assertEq(swa.currentRegistrationBurn(), 500 ether);

        vm.prank(alice);
        uint64 s1 = swa.openAutoStream{value: 1_500 ether}(alice);
        assertEq(s1, 100);
        // Immediate second opening costs 2x burn (1,000 FIL)
        assertEq(swa.currentRegistrationBurn(), 1_000 ether);

        vm.prank(bob);
        uint64 s2 = swa.openAutoStream{value: 2_000 ether}(bob);
        assertEq(s2, 101);
        assertEq(swa.currentRegistrationBurn(), 2_000 ether);

        // Advance 14 days (1 halflife = 2 * HOLD) -> decays to 1,000 FIL
        vm.roll(block.number + 2 * HOLD);
        assertEq(swa.currentRegistrationBurn(), 1_000 ether);

        // Advance 28 more days -> back to floor 500 FIL
        vm.roll(block.number + 4 * HOLD);
        assertEq(swa.currentRegistrationBurn(), 500 ether);
    }

    function test_flashLockAcross7DayTimelockReverts() public {
        vm.prank(alice);
        uint64 sid = swa.openAutoStream{value: 1_500 ether}(alice);
        vm.roll(block.number + HOLD + 1);

        // 2-day lock (< 14-day minLock = 2 * HOLD) MUST revert
        vm.prank(attacker);
        vm.expectRevert(abi.encodeWithSelector(WeirSWA.FlashLockRejected.selector, 5_760, 2 * HOLD));
        swa.lockForStream{value: 100_000 ether}(sid, 5_760);

        // Full 14-day lock succeeds
        vm.prank(alice);
        uint256 posId = swa.lockForStream{value: 100_000 ether}(sid, 2 * HOLD);
        vm.prank(alice);
        vm.expectRevert(WeirSWA.LockNotMatured.selector);
        swa.unlockPosition(posId);

        vm.roll(block.number + 2 * HOLD);
        uint256 balBefore = alice.balance;
        vm.prank(alice);
        swa.unlockPosition(posId);
        assertEq(alice.balance - balBefore, 100_000 ether);
    }

    function test_burnAnchorCapsCartelCaptureRegardlessOfLockShare() public {
        // Advance into Q4 (w1 = 80%, w2_reserved = 15%, budget = 4% = ~30.7k FIL/period) so burn-anchor is binding
        uint256 q4Ep = ACT_EPOCH + 3 * Q_EPOCHS + 100;
        vm.roll(q4Ep);
        swa.quarterlyGateCheck(false);

        vm.prank(alice);
        uint64 honestId = swa.openAutoStream{value: 1_500 ether}(alice);
        vm.prank(attacker);
        uint64 cartelId = swa.openAutoStream{value: 2_000 ether}(attacker);
        vm.roll(q4Ep + HOLD + 10);

        // Cartel locks 3x as much FIL (600k vs 200k), but burns only 2k FIL vs honest 20k FIL
        vm.prank(alice);
        swa.lockForStream{value: 200_000 ether}(honestId, 10 * HOLD);
        vm.prank(attacker);
        swa.lockForStream{value: 600_000 ether}(cartelId, 10 * HOLD);

        vm.prank(alice);
        swa.burnForStream{value: 20_000 ether}(honestId);
        vm.prank(attacker);
        swa.burnForStream{value: 2_000 ether}(cartelId);

        swa.executeAutoReweight();
        uint256 afterRamp = q4Ep + 4 * HOLD + 20;
        vm.roll(afterRamp);
        f02.applyDue();

        uint64 wHonest = f02.getStreamWeightAt(honestId, int64(uint64(afterRamp)));
        uint64 wCartel = f02.getStreamWeightAt(cartelId, int64(uint64(afterRamp)));

        // Honest stream MUST earn significantly higher weight than the 75%-lock low-burn cartel!
        assertGt(wHonest, wCartel * 5);
        assertTrue(f02.verifyCurrentEnvelope(int64(uint64(afterRamp))));
    }

    function test_gateBlackoutPreventsBlockingQuarterlyGateCheck() public {
        vm.prank(alice);
        uint64 sid = swa.openAutoStream{value: 1_500 ether}(alice);
        vm.roll(block.number + HOLD + 10);
        vm.prank(alice);
        swa.lockForStream{value: 100_000 ether}(sid, 6 * HOLD);

        // Move inside 7-day blackout right before Q3 closes
        uint64 q3End = ACT_EPOCH + 3 * Q_EPOCHS;
        vm.roll(q3End - 5_000);
        assertTrue(swa.inGateBlackout());
        vm.expectRevert(WeirSWA.GateBlackoutActive.selector);
        swa.executeAutoReweight();

        // Q3 ends -> quarterlyGateCheck succeeds cleanly without PendingWeightWrite!
        vm.roll(q3End + 100);
        swa.quarterlyGateCheck(true);
        assertEq(swa.gateSteps(), 1);
        assertTrue(f02.verifyCurrentEnvelope(int64(uint64(block.number) + HOLD)));
    }

    function test_unilateralSingleMultisigVetoAndEmergencySlash() public {
        vm.prank(alice);
        uint64 sid = swa.openAutoStream{value: 1_500 ether}(alice);
        vm.roll(block.number + HOLD + 10);
        vm.prank(alice);
        swa.lockForStream{value: 100_000 ether}(sid, 6 * HOLD);
        vm.prank(alice);
        swa.burnForStream{value: 15_000 ether}(sid);

        swa.executeAutoReweight();
        assertTrue(f02.hasPendingSetWeight());

        // Single owner (owner2 alone) cancels pending auto reweight during 7-day HOLD!
        vm.prank(owner2);
        swa.cancelPendingWeight();
        assertFalse(f02.hasPendingSetWeight());
        assertEq(swa.pendingWeightUntil(), 0);

        // Single owner emergency-slashes abusive stream bond to BURN_SINK
        uint256 burnBefore = swa.BURN_SINK().balance;
        vm.prank(owner1);
        swa.emergencySlashStream(sid);
        assertEq(swa.BURN_SINK().balance - burnBefore, 1_000 ether);
        assertEq(swa.activeAutoCount(), 0);
    }

    function test_autoStreamVaultDrainsTombstoneInOneTxAndPrunesAfterImmunity() public {
        // Fill all 4 auto slots
        uint64[4] memory ids;
        for (uint256 i = 0; i < 4; i++) {
            uint256 req = swa.currentRegistrationBurn() + 1_000 ether;
            vm.prank(alice);
            ids[i] = swa.openAutoStream{value: req}(alice);
            vm.roll(block.number + 10);
        }
        assertEq(swa.activeAutoCount(), 4);

        // Activate and accrue rewards to stream 100
        vm.roll(block.number + HOLD + 10);
        vm.prank(alice);
        swa.lockForStream{value: 100_000 ether}(ids[0], 10 * HOLD);
        vm.prank(alice);
        swa.burnForStream{value: 10_000 ether}(ids[0]);
        swa.executeAutoReweight();
        vm.roll(block.number + 3 * HOLD + 10);
        f02.simulateAccrual{value: 10_000 ether}();

        // While all 4 slots are inside 90-day immunity, a 5th open MUST revert AllSlotsImmune
        uint256 req5 = swa.currentRegistrationBurn() + 1_000 ether;
        vm.prank(bob);
        vm.expectRevert(WeirSWA.AllSlotsImmune.selector);
        swa.openAutoStream{value: req5}(bob);

        // Advance past 90-day immunity -> 5th challenger prunes lowest-scoring stream (101, 0 burn)
        vm.roll(block.number + Q_EPOCHS + 10);
        uint256 reqAfter = swa.currentRegistrationBurn() + 1_000 ether;
        vm.prank(bob);
        uint64 s5 = swa.openAutoStream{value: reqAfter}(bob);
        assertEq(s5, 104);
        assertEq(swa.activeAutoCount(), 4);

        // Even if we emergency-remove ids[0] which HAS accrued FIL, its single AutoStreamVault tombstone
        // drains completely in 1 permissionless f02.claim() tx, resetting tombstoneRowsUsed to 0!
        vm.prank(owner1);
        swa.emergencySlashStream(ids[0]);
        vm.roll(block.number + HOLD + 1);
        f02.applyDue();
        assertGt(f02.tombstoneRowsUsed(), 0);

        uint256 claimed = f02.claim(ids[0]);
        assertGt(claimed, 0);
        assertEq(f02.tombstoneRowsUsed(), 0);
        assertEq(swa.getAutoStream(ids[0]).vault.balance, claimed);
    }

    function test_hostileRevertingRecipientLocksTombstoneWithoutVault() public {
        // Demonstrates directly on MockF02RewardActor why untrusted recipients without AutoStreamVault DoS f02
        uint64 ep0 = uint64(vm.getBlockNumber());
        MockF02RewardActor rawF02 = new MockF02RewardActor(10);
        rawF02.setSWA(address(this));
        rawF02.initGenesisStream(1, WeightRecord(50e16, 0, int64(ep0), 50e16, 50e16), false, address(0));

        RevertingRecipient bad = new RevertingRecipient();
        Share[] memory sh = new Share[](1);
        sh[0] = Share({recipient: address(bad), share: WeirConstants.DENOM});
        rawF02.registerStream(100, WeightRecord(10e16, 0, int64(ep0 + 10), 10e16, 10e16), sh, ep0 + 10);
        vm.roll(ep0 + 15);
        rawF02.simulateAccrual{value: 100 ether}();
        rawF02.removeStream(100);
        vm.roll(ep0 + 30);
        rawF02.applyDue();

        // Tombstone is stuck: permissionless claim reverts on hostile recipient!
        assertEq(rawF02.tombstoneRowsUsed(), 64);
        vm.expectRevert(abi.encodeWithSelector(MockF02RewardActor.ClaimSendFailed.selector, address(bad)));
        rawF02.claim(100);
    }
}
