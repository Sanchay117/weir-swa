// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

import {WeirSWA} from "../../src/WeirSWA.sol";

/// @title StorageLayoutProbe
/// @notice Mirrors filecoin-project/solstice/test/layout/StorageLayoutProbe.sol.
///         Exposes every ERC-7201 namespaced struct so `forge inspect StorageLayoutProbe storageLayout`
///         and `tools/storage_layout.py --check` verify UUPS upgrade safety.
contract StorageLayoutProbe {
    WeirSWA.WeirStorage internal weir;
}
