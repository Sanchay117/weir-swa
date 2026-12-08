// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {FVMRewardCBOR, FVMRewardMethod} from "../src/FVMRewardCBOR.sol";
import {PendingOp, Share, WeightRecord, WeightRecordUpdate, WeirConstants} from "../src/WeirTypes.sol";

/// @title FVMRewardCBORTest
/// @notice Byte-for-byte DAG-CBOR wire vector parity tests mirroring
///         filecoin-project/solstice/src/lib/FVMRewards.sol and builtin-actors#1764.
contract FVMRewardCBORTest is Test {
    // Masked ID address helper matching FVM precompile convention (0xff + 11 zero bytes + u64 actor ID)
    function _maskedId(uint64 id) internal pure returns (address) {
        return address(uint160((uint256(0xff) << 152) | uint256(id)));
    }

    function test_frc0042MethodNumbersMatchSolsticeExactly() public pure {
        assertEq(FVMRewardMethod.REGISTER_STREAM, 386660827);
        assertEq(FVMRewardMethod.REMOVE_STREAM, 1623858416);
        assertEq(FVMRewardMethod.SET_WEIGHT_RECORDS, 3362570548);
        assertEq(FVMRewardMethod.STEP_WEIGHT_RECORDS, 3951753085);
        assertEq(FVMRewardMethod.SET_DISTRIBUTION, 3872725033);
        assertEq(FVMRewardMethod.CANCEL_PENDING, 187585191);
        assertEq(FVMRewardMethod.SET_SHARES, 2414422607);
        assertEq(FVMRewardMethod.CLAIM, 4045527845);
        assertEq(FVMRewardMethod.REPLACE_ADDRESS, 3068846150);
    }

    function test_maskedIdAddressEncodesAsProtocol0Leb128() public pure {
        // f099 burn sentinel: bytes(2) [0x00, 0x63] => 0x420063
        assertEq(FVMRewardCBOR.encodeAddress(_maskedId(99)), hex"420063");
        // f02 reward actor: bytes(2) [0x00, 0x02] => 0x420002
        assertEq(FVMRewardCBOR.encodeAddress(_maskedId(2)), hex"420002");
        // f0128 -> LEB128 varint [0x80, 0x01] => bytes(3) [0x00, 0x80, 0x01] => 0x43008001
        assertEq(FVMRewardCBOR.encodeAddress(_maskedId(128)), hex"43008001");
        // f0100000 (0x186a0) -> LEB128 [0xa0, 0x8d, 0x06] => 0x4400a08d06
        assertEq(FVMRewardCBOR.encodeAddress(_maskedId(100_000)), hex"4400a08d06");
    }

    function test_evmAddressEncodesAsF410DelegatedAddress() public pure {
        address vault = 0x66C11A9F6dfEC3c1557958cF9f575a023EB01421; // Mainnet Solstice SWA
        assertEq(
            FVMRewardCBOR.encodeAddress(vault),
            hex"56040a66c11a9f6dfec3c1557958cf9f575a023eb01421"
        );
    }

    function test_negativeSlopeEncodesInCborMajorType1ShortestForm() public pure {
        // -1 -> major 1, arg 0 => 0x20
        assertEq(FVMRewardCBOR.encodeInt(-1), hex"20");
        // -24 -> major 1, arg 23 => 0x37
        assertEq(FVMRewardCBOR.encodeInt(-24), hex"37");
        // -25 -> major 1, arg 24 => 0x3818
        assertEq(FVMRewardCBOR.encodeInt(-25), hex"3818");
        // FIP-0118 consensus slope -190_132_864_846 -> -1 - (-190132864846) = 190132864845 = 0x0000002c44cd474d
        // Major 1 + 8-byte u64 (0x3b)
        assertEq(FVMRewardCBOR.encodeInt(-190_132_864_846), hex"3b0000002c44cd474d");
        // Boundary: type(int64).min (-2^63) -> -1 - (-2^63) = 2^63 - 1 = 0x7fffffffffffffff (no overflow)
        assertEq(FVMRewardCBOR.encodeInt(type(int64).min), hex"3b7fffffffffffffff");
    }

    function test_cancelPendingWeightAndRemoveStreamExactWireVectors() public pure {
        // CancelPendingWeight(SET_WEIGHT = 0) -> [null, 0] => 0x82 f6 00
        assertEq(FVMRewardCBOR.encodeCancelPendingWeight(PendingOp.SET_WEIGHT), hex"82f600");
        // CancelPending(id=100, REGISTER=2) -> [100, 2] => 0x82 1864 02
        assertEq(FVMRewardCBOR.encodeCancelPending(100, PendingOp.REGISTER), hex"82186402");
        // RemoveStream(id=100) -> [100] => 0x81 1864
        assertEq(FVMRewardCBOR.encodeRemoveStream(100), hex"811864");
    }

    function test_registerExplicitAutoStreamSingleVaultWireVector() public pure {
        address swa = 0x66C11A9F6dfEC3c1557958cF9f575a023EB01421;
        address vault = 0x0339f205314C8210AF7Cb075d1A96D012e7896a9;
        WeightRecord memory zeroRec = WeightRecord({vStart: 0, slope: 0, tStart: 6_490_440, floor: 0, cap: 0});
        Share[] memory shares = new Share[](1);
        shares[0] = Share({recipient: vault, share: WeirConstants.DENOM});

        bytes memory encoded = FVMRewardCBOR.encodeRegisterExplicitStream(100, zeroRec, swa, shares, 6_490_440);
        // [100, [0, 0, 6490440 (0x00630948), 0, 0], [swa_f410, [[vault_f410, 1e18 (0x0de0b6b3a7640000)]]], 6490440]
        bytes memory expected = bytes.concat(
            hex"84",          // array(4)
            hex"1864",        // uint(100)
            hex"8500001a006309480000", // WeightRecord [0, 0, 6490440, 0, 0]
            hex"82",          // distribution [writer, shares]
            hex"56040a66c11a9f6dfec3c1557958cf9f575a023eb01421",
            hex"8182",        // shares array(1) -> pair array(2)
            hex"56040a0339f205314c8210af7cb075d1a96d012e7896a9",
            hex"1b0de0b6b3a7640000", // 1e18 (DENOM)
            hex"1a00630948"   // activationEpoch 6490440
        );
        assertEq(encoded, expected);
    }

    function test_setWeightRecordsExactWireVector() public pure {
        WeightRecordUpdate[] memory updates = new WeightRecordUpdate[](1);
        updates[0] = WeightRecordUpdate({
            id: 100,
            record: WeightRecord({
                vStart: 1e16,
                slope: 248015873015, // positive linear ramp
                tStart: 6_490_440,
                floor: 1e16,
                cap: 2e16
            })
        });
        bytes memory encoded = FVMRewardCBOR.encodeWeightRecords(updates);
        // [[[100, [1e16, 248015873015, 6490440, 1e16, 2e16]]]]
        bytes memory expected = bytes.concat(
            hex"818182",            // outer tuple(1) -> updates(1) -> pair(2)
            hex"1864",              // stream id 100
            hex"85",                // WeightRecord(5)
            hex"1b002386f26fc10000",// 1e16
            hex"1b00000039bee5e3f7",// 248015873015
            hex"1a00630948",        // 6490440
            hex"1b002386f26fc10000",// 1e16
            hex"1b00470de4df820000" // 2e16
        );
        assertEq(encoded, expected);
    }

    function test_claimSingleVaultWireVector() public pure {
        address[] memory wallets = new address[](1);
        wallets[0] = 0x0339f205314C8210AF7Cb075d1A96D012e7896a9;
        assertEq(
            FVMRewardCBOR.encodeClaim(100, wallets),
            hex"8218648156040a0339f205314c8210af7cb075d1a96d012e7896a9"
        );
    }
}
