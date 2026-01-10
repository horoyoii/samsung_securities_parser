from enum import Enum


class TransactionType(str, Enum):
    """Samsung Securities Transaction Types."""
    
    BUY = "BUY"
    SELL = "SELL"
    DEPOSIT = "DEPOSIT"
    WITHDRAW = "WITHDRAW"
    DIVIDEND = "DIVIDEND"
    TAX = "TAX"
    INTEREST = "INTEREST"
    EXCHANGE = "EXCHANGE"  # 환전
    OTHER = "OTHER"
