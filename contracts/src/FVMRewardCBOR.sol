// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {PendingOp, Share, WeightRecord, WeightRecordUpdate} from "./WeirTypes.sol";

/// @title FVMRewardMethod
/// @notice Exact FRC-0042 method numbers from filecoin-project/solstice/src/lib/FVMRewardMethod.sol
///         and filecoin-project/builtin-actors#1764 (FIP-0118).
library FVMRewardMethod {
    uint64 internal constant REGISTER_STREAM = 386660827;
    uint64 internal constant REMOVE_STREAM = 1623858416;
    uint64 internal constant SET_WEIGHT_RECORDS = 3362570548;
    uint64 internal constant STEP_WEIGHT_RECORDS = 3951753085;
    uint64 internal constant SET_DISTRIBUTION = 3872725033;
    uint64 internal constant CANCEL_PENDING = 187585191;
    uint64 internal constant SET_SHARES = 2414422607;
    uint64 internal constant CLAIM = 4045527845;
    uint64 internal constant REPLACE_ADDRESS = 3068846150;
    uint64 internal constant REWARD_ACTOR_ID = 2;
}

/// @title FVMRewardCBOR
/// @notice Byte-for-byte DAG-CBOR wire encoder matching filecoin-project/solstice/src/lib/FVMRewards.sol.
/// @dev Produces canonical definite-length DAG-CBOR arrays with shortest-form integers, protocol-0
///      LEB128 varint encoding for masked ID addresses (including f099 burn sentinel), and protocol-4
///      f410 delegated encoding for EVM addresses (including AutoStreamVault contracts).
library FVMRewardCBOR {
    error ValueOutOfRange(int256 value);

    function encodeHead(uint8 major, uint64 value) internal pure returns (bytes memory) {
        uint8 base = major << 5;
        if (value < 24) {
            return abi.encodePacked(uint8(base | uint8(value)));
        }
        if (value < 0x100) {
            return abi.encodePacked(uint8(base | 24), uint8(value));
        }
        if (value < 0x10000) {
            return abi.encodePacked(uint8(base | 25), uint16(value));
        }
        if (value < 0x100000000) {
            return abi.encodePacked(uint8(base | 26), uint32(value));
        }
        return abi.encodePacked(uint8(base | 27), uint64(value));
    }

    function encodeUint(uint64 v) internal pure returns (bytes memory) {
        return encodeHead(0, v);
    }

    function encodeInt(int64 v) internal pure returns (bytes memory) {
        if (v < 0) {
            // CBOR major type 1 stores (-1 - v) as unsigned 64-bit integer
            uint64 mag = uint64(int64(-1) - v);
            return encodeHead(1, mag);
        }
        return encodeHead(0, uint64(v));
    }

    function encodeArrayHeader(uint64 count) internal pure returns (bytes memory) {
        return encodeHead(4, count);
    }

    /// @notice Encodes masked ID addresses (`0xff` + 11 zero bytes + u64 actor ID) as protocol-0
    ///         LEB128 varints (e.g. f099 -> 0x420063), and standard EVM addresses as f410 (0x56040a + 20B).
    function encodeAddress(address a) internal pure returns (bytes memory) {
        uint256 v = uint256(uint160(a));
        if ((v >> 64) == (uint256(0xff) << 88)) {
            uint64 id = uint64(v);
            uint256 varintLen = 1;
            for (uint64 rest = id >> 7; rest != 0; rest >>= 7) {
                varintLen++;
            }
            bytes memory payload = new bytes(varintLen + 1);
            payload[0] = 0x00; // Filecoin protocol 0 (ID address)
            uint256 idx = 1;
            while (id > 0x7f) {
                payload[idx++] = bytes1(uint8((id & 0x7f) | 0x80));
                id >>= 7;
            }
            payload[idx] = bytes1(uint8(id));
            return bytes.concat(encodeHead(2, uint64(payload.length)), payload);
        }
        // Protocol 4, EAM namespace 10 (0x0a), 20-byte EVM address => 22-byte CBOR byte string (0x56)
        return abi.encodePacked(bytes3(0x56040a), a);
    }

    /// @dev `[v_start, slope, t_start, floor, cap]` matching f02 WeightRecord tuple order.
    function encodeWeightRecord(WeightRecord memory r) internal pure returns (bytes memory) {
        return bytes.concat(
            encodeArrayHeader(5),
            encodeUint(r.vStart),
            encodeInt(r.slope),
            encodeInt(r.tStart),
            encodeUint(r.floor),
            encodeUint(r.cap)
        );
    }

    /// @dev `[[recipient, share], ...]`
    function encodeShares(Share[] memory shares) internal pure returns (bytes memory) {
        bytes memory out = encodeArrayHeader(uint64(shares.length));
        for (uint256 i = 0; i < shares.length; i++) {
            out = bytes.concat(out, encodeArrayHeader(2), encodeAddress(shares[i].recipient), encodeUint(shares[i].share));
        }
        return out;
    }

    /// @notice Params CBOR for SetWeightRecords & StepWeightRecords: `[[[id, record], ...]]`.
    function encodeWeightRecords(WeightRecordUpdate[] memory updates) internal pure returns (bytes memory) {
        bytes memory inner = encodeArrayHeader(uint64(updates.length));
        for (uint256 i = 0; i < updates.length; i++) {
            inner = bytes.concat(
                inner, encodeArrayHeader(2), encodeUint(updates[i].id), encodeWeightRecord(updates[i].record)
            );
        }
        return bytes.concat(encodeArrayHeader(1), inner);
    }

    /// @notice Params CBOR for explicit RegisterStream: `[id, record, [writer, shares], activationEpoch]`.
    function encodeRegisterExplicitStream(
        uint64 id,
        WeightRecord memory record,
        address writer,
        Share[] memory shares,
        uint64 activationEpoch
    ) internal pure returns (bytes memory) {
        return bytes.concat(
            encodeArrayHeader(4),
            encodeUint(id),
            encodeWeightRecord(record),
            encodeArrayHeader(2),
            encodeAddress(writer),
            encodeShares(shares),
            encodeUint(activationEpoch)
        );
    }

    /// @notice Params CBOR for implicit RegisterStream: `[id, record, null, activationEpoch]`.
    function encodeRegisterImplicitStream(uint64 id, WeightRecord memory record, uint64 activationEpoch)
        internal
        pure
        returns (bytes memory)
    {
        return bytes.concat(
            encodeArrayHeader(4),
            encodeUint(id),
            encodeWeightRecord(record),
            hex"f6", // CBOR null
            encodeUint(activationEpoch)
        );
    }

    /// @notice Params CBOR for RemoveStream: `[id]`.
    function encodeRemoveStream(uint64 id) internal pure returns (bytes memory) {
        return bytes.concat(encodeArrayHeader(1), encodeUint(id));
    }

    /// @notice Params CBOR for CancelPendingWeight (schedule-wide): `[null, op]`.
    function encodeCancelPendingWeight(PendingOp op) internal pure returns (bytes memory) {
        return bytes.concat(encodeArrayHeader(2), hex"f6", encodeUint(uint64(op)));
    }

    /// @notice Params CBOR for CancelPending (per-stream): `[id, op]`.
    function encodeCancelPending(uint64 id, PendingOp op) internal pure returns (bytes memory) {
        return bytes.concat(encodeArrayHeader(2), encodeUint(id), encodeUint(uint64(op)));
    }

    /// @notice Params CBOR for Claim: `[id, [wallet, ...]]`.
    function encodeClaim(uint64 id, address[] memory wallets) internal pure returns (bytes memory) {
        bytes memory ws = encodeArrayHeader(uint64(wallets.length));
        for (uint256 i = 0; i < wallets.length; i++) {
            ws = bytes.concat(ws, encodeAddress(wallets[i]));
        }
        return bytes.concat(encodeArrayHeader(2), encodeUint(id), ws);
    }
}
