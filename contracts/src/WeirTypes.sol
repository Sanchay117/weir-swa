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
