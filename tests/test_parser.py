import os
import pytest
from pathlib import Path
from samsung_securities_parser import SamsungPdfParser

# Get directory of current file
TEST_DIR = Path(__file__).parent
PDF_PATH = TEST_DIR / "samsung.pdf"

@pytest.mark.skipif(not PDF_PATH.exists(), 
                    reason=f"Samsung PDF file not found at {PDF_PATH}")
def test_samsung_pdf_parser():
    print("\nSTARTING TEST")
    # Password might need to be configurable
    password = "931027" 
    
    with open(PDF_PATH, "rb") as f:
        file_bytes = f.read()
        
    parser = SamsungPdfParser()
    result = parser.parse(file_bytes, password)
    
    print("\n--- Samsung Parser Result ---")
    print(f"Account: {result.account_number} ({result.account_name})")
    print(f"Transactions: {len(result.transactions)}")
    
    for tx in result.transactions:
        print(f"[{tx.transaction_at}] {tx.transaction_type} {tx.symbol_name} "
              f"Qty:{tx.quantity} Price:{tx.price} Amt:{tx.amount} "
              f"Cur:{tx.currency} (Raw: {tx.note})")
        
    # Validations
    assert result.account_number is not None
    assert len(result.transactions) > 0
    
    for tx in result.transactions:
        # Check Multi-line handling
        assert "\n" not in tx.symbol_name
        assert "\n" not in (tx.note or "")
