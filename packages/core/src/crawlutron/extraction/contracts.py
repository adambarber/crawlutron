"""Pure compiler/validator for bounded extraction contracts -- the single chokepoint."""

from __future__ import annotations

from crawlutron.extraction._contract_compile import compile_schema
from crawlutron.extraction._contract_eval import evaluate_contracts, evaluate_contracts_blocks
from crawlutron.extraction._contract_types import ContractBlock, ContractViolation

# Re-exported: keep the names bound on this module for callers and tests.
ContractBlock = ContractBlock
ContractViolation = ContractViolation
compile_schema = compile_schema
evaluate_contracts = evaluate_contracts
evaluate_contracts_blocks = evaluate_contracts_blocks
