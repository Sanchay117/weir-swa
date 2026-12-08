// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.28;

/// @title AutoStreamVault
/// @notice Deterministic, non-reverting single-recipient sink contract deployed per automatic stream.
/// @dev Guarantees that f02 permissionless Claim() always succeeds in 1 tx upon stream removal,
///      making 64-recipient tombstone-locking DoS against f02's 256-row tombstone cap impossible.
contract AutoStreamVault {
    uint64 public immutable streamId;
    address public immutable swa;
    address public beneficiary;

    error OnlyBeneficiary();
    error ZeroAddress();
    error TransferFailed();

    event Received(uint256 amount);
    event Withdrawn(address indexed to, uint256 amount);
    event BeneficiaryUpdated(address indexed previous, address indexed next);

    constructor(uint64 _streamId, address _swa, address _beneficiary) {
        if (_beneficiary == address(0)) revert ZeroAddress();
        streamId = _streamId;
        swa = _swa;
        beneficiary = _beneficiary;
    }

    /// @notice Non-reverting native FIL sink so f02 Claim() can never fail on Send.
    receive() external payable {
        emit Received(msg.value);
    }

    /// @notice Pull-based withdrawal for the stream's beneficiary or downstream splitter contract.
    function withdraw(address payable to, uint256 amount) external {
        if (msg.sender != beneficiary) revert OnlyBeneficiary();
        if (to == address(0)) revert ZeroAddress();
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Withdrawn(to, amount);
    }

    function setBeneficiary(address next) external {
        if (msg.sender != beneficiary) revert OnlyBeneficiary();
        if (next == address(0)) revert ZeroAddress();
        address prev = beneficiary;
        beneficiary = next;
        emit BeneficiaryUpdated(prev, next);
    }
}
