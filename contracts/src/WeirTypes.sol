// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

library WeirConstants {
    uint64 internal constant DENOM = 1e18;
    uint64 internal constant PCT = 1e16;
    uint64 internal constant CONSENSUS_ID = 1;
    uint64 internal constant SERVICE_ID = 2;
    uint64 internal constant AUTO_STREAM_ID_START = 100;
    uint256 internal constant MAX_STREAMS = 8;
    uint256 internal constant MAX_RECIPIENTS = 64;
    uint256 internal constant MAX_TOMBSTONE_ROWS = 256;
    uint64 internal constant GATE_STEPS = 8;
    uint64 internal constant W2_BASE = 10e16;
    uint64 internal constant W2_STEP = 5e16;
    uint64 internal constant W2_CAP = 50e16;
}

enum PendingOp {
    SET_WEIGHT,
    STEP_WEIGHT,
    REGISTER,
    REMOVE,
    SET_DISTRIBUTION
}

struct WeightRecord {
    uint64 vStart;
    int64 slope;
    int64 tStart;
    uint64 floor;
    uint64 cap;
}

struct WeightRecordUpdate {
    uint64 id;
    WeightRecord record;
}

struct Share {
    address recipient;
    uint64 share;
}

library F02Math {
    function evaluateRecord(WeightRecord memory r, int64 epoch) internal pure returns (uint64) {
        // int256 safely holds vStart + slope * (epoch - tStart) for ALL int64/uint64 inputs without overflow
        // (max |slope * delta| <= 2^63 * 2^64 = 2^127 << 2^255).
        unchecked {
            int256 delta = int256(epoch) - int256(r.tStart);
            int256 val = int256(uint256(r.vStart)) + int256(r.slope) * delta;
            if (val > int256(uint256(r.cap))) return r.cap;
            if (val < int256(uint256(r.floor))) return r.floor;
            return uint64(uint256(val));
        }
    }

    function asymptoticWeight(WeightRecord memory r) internal pure returns (uint64) {
        if (r.slope > 0) return r.cap;
        if (r.slope < 0) return r.floor;
        return r.vStart;
    }
}
