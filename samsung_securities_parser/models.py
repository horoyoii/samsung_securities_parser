from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Dict, Any
from .enums import TransactionType


@dataclass
class SamsungTransaction:
    """Samsung Securities Transaction Data."""

    transaction_type: TransactionType
    symbol_name: str
    symbol_code: str  # NOTE: PDF usually doesn't have symbol code, unless we infer it or it's hidden? Image doesn't show code. We might leave it empty.
    transaction_at: datetime
    quantity: float
    price: float
    amount: float  # Transaction amount (gross)
    fee: float
    tax: float
    balance: float
    currency: str  # KRW, USD
    note: str
    is_fractional: bool
    
    # Original raw data for debugging
    raw_data: Dict[str, Any]


@dataclass
class SamsungParseResult:
    """Samsung Securities Parse Result."""

    account_number: str
    account_name: str
    transactions: list[SamsungTransaction]
    metadata: Dict[str, Any]
