import io
import re
from datetime import datetime
from typing import List, Dict, Any, Optional

import pdfplumber

from .models import SamsungParseResult, SamsungTransaction
from .enums import TransactionType


class SamsungPdfParser:
    """Parser for Samsung Securities PDF statements."""

    def parse(self, file_bytes: bytes, password: str) -> SamsungParseResult:
        """Parse PDF binary data."""
        with pdfplumber.open(io.BytesIO(file_bytes), password=password) as pdf:
            if not pdf.pages:
                raise ValueError("PDF is empty")

            # 1. Parse Account Info from the first page
            # Note: Sometimes account info is on every page, but checking first is sufficient usually.
            first_page = pdf.pages[0]
            first_page_text = first_page.extract_text()
            account_info = self._parse_account_info(first_page_text)

            transactions = []

            # 2. Iterate through all pages to extract tables
            for page in pdf.pages:
                # tables = page.extract_tables()
                # extract_tables() returns a list of tables, where each table is a list of rows.
                # Use extract_table() settings if needed, but default often works.
                tables = page.extract_tables()
                
                for table in tables:
                    parsed_txs = self._parse_table(table)
                    transactions.extend(parsed_txs)

        return SamsungParseResult(
            account_number=account_info.get("number", "Unknown"),
            account_name=account_info.get("name", "Unknown"),
            transactions=transactions,
            metadata={"source": "samsung_pdf"},
        )

    def _parse_account_info(self, text: str) -> Dict[str, str]:
        """Extract account number and name from text headers."""
        info = {}
        # Example: "계좌번호 7113414972-01 종합(평생혜택)"
        # Note: The separator might be vertical bar or just headers. 
        # Image shows: box with labels. 
        # Text extraction might result in: "계좌번호 7113414972-01 ... 고객명 이영민"
        
        # Regex for Account Number: 10-14 digits, maybe hyphen
        # Looking for "계좌번호" followed by digits
        
        # Clean text
        text = text.replace("\n", " ")
        
        # Try to find Account Number
        # Support pattern like "7113414972-01"
        acc_match = re.search(r"계좌번호\s*[:|]?\s*([\d-]+)", text)
        if acc_match:
            info["number"] = acc_match.group(1).strip()
            
        # Try to find Name
        # "고객명" or "예금주"
        name_match = re.search(r"고객명\s*[:|]?\s*(\S+)", text)
        if name_match:
            info["name"] = name_match.group(1).strip()
            
        return info

    def _parse_table(self, table: List[List[str]]) -> List[SamsungTransaction]:
        """Parse a single table."""
        if not table:
            return []

        # 1. Headers Detection
        # Headers: 거래일자, 거래명, 종목명, 수량, 단가, 거래금액, 정산금액, 수수료, 제세금, 잔고수량, 외화거래금액, 외화정산금액, 처리시간
        header_row_idx = -1
        headers_map = {}
        
        required_headers = ["거래일자", "거래명", "종목명", "수량", "거래금액"]
        
        for i, row in enumerate(table):
            # Clean row values
            row_clean = [col.replace("\n", "").replace(" ", "") if col else "" for col in row]
            
            # Check if this row looks like a header
            # Check for subset of known headers
            match_count = sum(1 for h in required_headers if h in row_clean)
            if match_count >= 3: # Arbitrary threshold
                header_row_idx = i
                # Map column indices
                for col_idx, value in enumerate(row_clean):
                    headers_map[value] = col_idx
                break
        
        if header_row_idx == -1:
            return []

        # 2. Parse Rows
        transactions = []
        for row in table[header_row_idx + 1:]:
            # Clean cell values: remove newlines
            clean_row = [str(col).strip() if col else "" for col in row]
            
            # Skip empty rows logic
            if not clean_row[0]: 
                continue
                
            # If "거래일자" is NOT a date, skip (continuation row?)
            # Valid date format: YYYY/MM/DD
            date_str = clean_row[headers_map.get("거래일자", 0)]
            if not re.match(r"\d{4}/\d{2}/\d{2}", date_str):
                continue

            try:
                tx = self._parse_row(clean_row, headers_map)
                transactions.append(tx)
            except Exception as e:
                # Log error or skip
                print(f"Error parsing row {clean_row}: {e}")
                continue
                
        return transactions

    def _parse_row(self, row: List[str], headers: Dict[str, int]) -> SamsungTransaction:
        """Parse a single row into SamsungTransaction."""
        # Helpers
        def get_val(key: str) -> str:
            idx = headers.get(key)
            if idx is not None and idx < len(row):
                return row[idx].replace("\n", "").strip()
            return ""
            
        def get_float(key: str) -> float:
            val = get_val(key)
            if not val:
                return 0.0
            val = val.replace(",", "")
            try:
                return float(val)
            except ValueError:
                return 0.0

        # 1. Date & Time
        date_str = get_val("거래일자")  # 2025/01/24
        time_str = get_val("처리시간")  # 01:04:12
        if not time_str:
            time_str = "00:00:00"
            
        dt_str = f"{date_str} {time_str}"
        transaction_at = datetime.strptime(dt_str, "%Y/%m/%d %H:%M:%S")
        
        # 2. Basic Fields
        tx_name = get_val("거래명")
        symbol_name = get_val("종목명")
        
        quantity = get_float("수량")
        price = get_float("단가")
        
        amount = get_float("거래금액") # KRW amount
        foreign_amount = get_float("외화거래금액") # USD amount?
        
        fee = get_float("수수료")
        tax = get_float("제세금")
        balance = get_float("잔고수량")
        
        # 3. Currency & Real Amount Logic
        # If '외화거래금액' exists (non-zero) and '거래금액' is 0, it's a foreign transaction (USD).
        # Exception: '외화매수' (Exchange). '거래금액' (KRW used) and '외화거래금액' (USD bought) might both exist?
        # Let's check Image 1: "외화매수", USD, KRW 1,499,988, USD 1,088.81
        # In this case, it is an EXCHANGE.
        
        currency = "KRW"
        final_amount = amount
        
        if foreign_amount > 0:
            if amount == 0:
                # Pure Foreign Transaction (Buy/Sell US Stock)
                currency = "USD"
                final_amount = foreign_amount
            elif "외화" in tx_name:
                # Exchange?
                # Usually we track based on the asset. 
                # If Symbol is "USD", it's currency.
                if symbol_name == "USD":
                    # It's an exchange.
                    # If we follow other parsers, we might store the TARGET amount?
                    # Or store both?
                    # For "외화매수" (Buy USD): We pay KRW (amount), get USD (foreign_amount).
                    # Typically we treat this as "BUY USD" -> Amount is USD quantity?
                    # Wait, standardizing exchange is tricky.
                    # Let's assume KAKAO/TOSS logic.
                    # Usually: Currency = "USD", Amount = foreign_amount (Quantity).
                    # Or Currency = "KRW", Amount = KRW.
                    
                    # Let's look at `KakaoAdapter` or `TossAdapter`.
                    # They map to `TransactionType.EXCHANGE`.
                    # Let's stick to extraction here. We set currency to "USD" if foreign_amount is significant?
                    pass
        
        # Refined Currency Logic:
        # If headers have "외화..." and val > 0, use it?
        # Simplistic: "미국" in tx_name or symbol leads to USD?
        # Image 1, Row 2: "미국(NASDAQ)..." -> "USD 애플". foreign_amount=405.62, amount=0.
        # So for stocks, if amount=0 and foreign_amount > 0, currency=USD, amount=foreign_amount.
        

        if amount == 0 and foreign_amount > 0:
            currency = "USD"
            final_amount = foreign_amount
            
            # Fix: If fee is 0 for foreign transaction, calculate it.
            # Rate: 0.25% (0.0025)
            if fee == 0:
                fee = final_amount * 0.0025
        # "USD 애플" -> "애플"? 
        # But wait, "USD 애플" might be the full name in the system.
        # Ideally we strip "USD " prefix if it exists, BUT the User might want to match "애플".
        # Let's clean it.
        # Also remove "USD " from "USD 마이크로소프트".
        # Be careful not to change "USD" (the currency symbol).
        
        cleaned_symbol = symbol_name
        if symbol_name.startswith("USD ") and symbol_name != "USD":
            cleaned_symbol = symbol_name[4:]
            
        # 5. Extract Symbol Code (e.g. "AMD(Advanced...)" -> "AMD")
        # Samsung PDF doesn't have a separate code field. We infer it from the name.
        symbol_code = cleaned_symbol
        if "(" in cleaned_symbol:
            # Take the part before parentheses (e.g., ticker for foreign stocks)
            symbol_code = cleaned_symbol.split("(")[0].strip()
        
        # 6. Transaction Type Mapping
        # Map raw string to Enum
        tx_type_raw = tx_name.replace(" ", "")
        transaction_type = TransactionType.OTHER
        
        if "매도" in tx_type_raw:
            transaction_type = TransactionType.SELL
        elif "매수" in tx_type_raw:
            # Check for Exchange
            if "외화매수" in tx_type_raw:
                transaction_type = TransactionType.EXCHANGE
            else:
                transaction_type = TransactionType.BUY
        elif "입금" in tx_type_raw:
             transaction_type = TransactionType.DEPOSIT
        elif "출금" in tx_type_raw:
             transaction_type = TransactionType.WITHDRAW
             
        # Check for fractional
        is_fractional = "소수점" in tx_name

        # Create Object
        return SamsungTransaction(
            transaction_type=transaction_type,
            symbol_name=cleaned_symbol,
            symbol_code=symbol_code,
            transaction_at=transaction_at,
            quantity=quantity,
            price=price,
            amount=final_amount,
            fee=fee,
            tax=tax,
            balance=balance,
            currency=currency,
            note=tx_name, # Use original transaction name as note
            is_fractional=is_fractional,
            raw_data={
                "transaction_name": tx_name,
                "original_symbol": symbol_name,
                "krw_amount": amount,
                "usd_amount": foreign_amount,
                "row_raw": row
            }
        )
