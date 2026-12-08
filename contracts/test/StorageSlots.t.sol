// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {MockF02RewardActor} from "../src/MockF02RewardActor.sol";
import {WeirSWA} from "../src/WeirSWA.sol";

/// @title StorageSlotsTest
/// @notice Pins Weir's ERC-7201 storage slot derivation, proves zero collision
///         with Solstice's live StreamWeightActor & UnanimousGovernance namespaces,
///         and verifies zero root-slot pollution via vm.load.
contract StorageSlotsTest is Test {
    MockF02RewardActor internal f02;
    WeirSWA internal swa;

    function setUp() public {
        f02 = new MockF02RewardActor(20_160);
        swa = new WeirSWA(f02, address(0xA1), address(0xB2), 20_160, 6_470_280, 262_974, 4e16);
    }

    function _erc7201(string memory id) internal pure returns (bytes32) {
        return keccak256(abi.encode(uint256(keccak256(bytes(id))) - 1)) & ~bytes32(uint256(0xff));
    }

    function test_weirStorageSlotMatchesExactErc7201Derivation() public view {
        bytes32 expected = _erc7201("filecoin.solstice.weir.storage");
        assertEq(swa.WEIR_STORAGE_SLOT(), expected);
        // Low byte MUST be zero per ERC-7201
        assertEq(uint256(expected) & 0xff, 0);
    }

    function test_weirSlotDoesNotCollideWithSolsticeNamespaces() public view {
        bytes32 weirSlot = swa.WEIR_STORAGE_SLOT();
        assertTrue(weirSlot != _erc7201("solstice.storage.GateParams"));
        assertTrue(weirSlot != _erc7201("solstice.storage.GateCheck"));
        assertTrue(weirSlot != _erc7201("solstice.storage.UnanimousGovernance"));
        assertTrue(weirSlot != _erc7201("openzeppelin.storage.Initializable"));
        assertTrue(weirSlot != _erc7201("openzeppelin.storage.UUPSUpgradeable"));
    }

    function test_weirLeavesRootSlotsUntouchedAndWritesAtNamespace() public view {
        // Zero legacy root-slot writes (safe for UUPS proxy inheritance alongside Solstice)
        for (uint256 i = 0; i < 8; i++) {
            assertEq(vm.load(address(swa), bytes32(i)), bytes32(0));
        }
        // Constructor initialized ws.maxAutoSlots (4) inside WEIR_STORAGE_SLOT slot 0 (offset 24..31 bytes)
        bytes32 word0 = vm.load(address(swa), swa.WEIR_STORAGE_SLOT());
        assertEq(uint64(uint256(word0) >> 192), 4);
    }
}
