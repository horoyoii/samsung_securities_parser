import io
import logging
import re
from datetime import datetime
from typing import Any

import pdfplumber

from .enums import TransactionType
from .models import SamsungParseResult, SamsungTransaction

logger = logging.getLogger(__name__)


class SamsungPdfParser:
    """Parser for Samsung Securities PDF statements."""

    _HEADER_PRIMARY_KEYWORDS: tuple[str, ...] = ("거래일자", "거래명")
    _TX_KEYWORDS: tuple[str, ...] = (
        "외화매수",
        "외화매도",
        "청약입고",
        "배당금입금",
        "세금출금",
        "매수",
        "매도",
        "입금",
        "출금",
        "청약",
        "추가납입",
        "대체입금",
        "이용료입금",
    )

    _ASCII_TICKER_PATTERN = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")

    def parse(self, file_bytes: bytes, password: str) -> SamsungParseResult:
        """Parse PDF binary data."""
        with pdfplumber.open(io.BytesIO(file_bytes), password=password) as pdf:
            if not pdf.pages:
                raise ValueError("PDF is empty")

            first_page_text = pdf.pages[0].extract_text() or ""
            account_info = self._parse_account_info(first_page_text)

            transactions: list[SamsungTransaction] = []
            warnings: list[str] = []

            for page_index, page in enumerate(pdf.pages):
                for table_index, table in enumerate(page.extract_tables() or []):
                    parsed_txs, table_warnings = self._parse_table(table)
                    transactions.extend(parsed_txs)
                    for warning in table_warnings:
                        warnings.append(f"p{page_index + 1}t{table_index + 1}: {warning}")

        metadata: dict[str, Any] = {"source": "samsung_pdf"}
        if warnings:
            metadata["warnings"] = warnings
            logger.warning("SamsungPdfParser parsed with %d warning(s)", len(warnings))

        return SamsungParseResult(
            account_number=account_info.get("number", "Unknown"),
            account_name=account_info.get("name", "Unknown"),
            transactions=transactions,
            metadata=metadata,
        )

    def _parse_account_info(self, text: str) -> dict[str, str]:
        """Extract account number and name from text headers."""
        info: dict[str, str] = {}
        compact = re.sub(r"\s+", "", text or "")

        acc_match = re.search(r"계좌번호([0-9\-]+)", compact)
        if acc_match:
            info["number"] = acc_match.group(1).strip()

        name_match = re.search(r"고객명([가-힣A-Za-z0-9_\-]+?)(조회구분|조회일자|$)", compact)
        if name_match:
            info["name"] = name_match.group(1).strip()

        return info

    def _parse_table(self, table: list[list[str | None]]) -> tuple[list[SamsungTransaction], list[str]]:
        """Parse a single table."""
        if not table:
            return [], []

        header_row_idx = self._find_header_row(table)
        if header_row_idx is None:
            return [], []

        transactions: list[SamsungTransaction] = []
        warnings: list[str] = []

        header_row = [cell or "" for cell in table[header_row_idx]]
        is_legacy_layout = self._is_legacy_header_row(header_row)

        data_start_idx = header_row_idx + 1
        if not is_legacy_layout and len(table) > header_row_idx + 1:
            secondary_row = [cell or "" for cell in (table[header_row_idx + 1] or [])]
            secondary_header = "".join(self._split_lines(" ".join(secondary_row)))
            if "거래번호" in secondary_header or "종목명" in secondary_header:
                data_start_idx = header_row_idx + 2

        for row_index, raw_row in enumerate(table[data_start_idx:], start=data_start_idx):
            if not raw_row or not any((cell or "").strip() for cell in raw_row):
                continue

            try:
                if is_legacy_layout:
                    tx = self._parse_legacy_row(raw_row)
                else:
                    tx = self._parse_two_level_row(raw_row)
            except Exception as exc:  # pragma: no cover - row-level 방어
                warnings.append(f"row {row_index + 1} parse error: {exc}")
                continue

            if tx is None:
                continue
            transactions.append(tx)

        return transactions, warnings

    def _find_header_row(self, table: list[list[str | None]]) -> int | None:
        for idx, row in enumerate(table):
            normalized_cells = [self._normalize_text(cell or "") for cell in row]
            joined = "|".join(normalized_cells)
            has_primary = all(keyword in joined for keyword in self._HEADER_PRIMARY_KEYWORDS)
            has_quantity = "거래수량" in joined or "수량" in joined
            has_amount = "거래금액" in joined or "정산금액" in joined
            if has_primary and has_quantity and has_amount:
                return idx
        return None

    def _is_legacy_header_row(self, row: list[str]) -> bool:
        joined = "|".join(self._normalize_text(cell) for cell in row)
        return "종목명" in joined and "단가" in joined

    def _parse_two_level_row(self, row: list[str | None]) -> SamsungTransaction | None:
        normalized_row = [cell or "" for cell in row]
        if len(normalized_row) < 12:
            normalized_row.extend([""] * (12 - len(normalized_row)))

        date_txt = self._extract_date(normalized_row[0])
        if not date_txt:
            return None

        time_txt = self._extract_time(normalized_row[11]) or "00:00:00"
        transaction_at = datetime.strptime(f"{date_txt} {time_txt}", "%Y/%m/%d %H:%M:%S")

        tx_name, symbol_name_raw = self._extract_transaction_name_and_symbol(normalized_row[1])
        quantity, price = self._parse_dual_numeric_cell(normalized_row[2])
        amount_krw, settlement_amount_krw = self._parse_dual_numeric_cell(normalized_row[3])
        tax, fee = self._parse_dual_numeric_cell(normalized_row[4])
        cash_balance, position_balance = self._parse_dual_numeric_cell(normalized_row[5])
        currency_code, foreign_amount = self._parse_currency_cell(normalized_row[8])
        foreign_settlement_amount = self._first_numeric_value(normalized_row[9])

        transaction_type = self._map_transaction_type(tx_name)
        currency, amount = self._resolve_currency_and_amount(
            transaction_type=transaction_type,
            amount_krw=amount_krw,
            foreign_amount=foreign_amount,
            currency_code=currency_code,
        )

        symbol_name = self._normalize_symbol_name(symbol_name_raw)
        symbol_code = self._infer_symbol_code(symbol_name)

        # 소수점 거래 여부는 거래명 기준으로 판별
        is_fractional = "소수점" in tx_name

        balance = position_balance if position_balance != 0 else cash_balance

        return SamsungTransaction(
            transaction_type=transaction_type,
            symbol_name=symbol_name,
            symbol_code=symbol_code,
            transaction_at=transaction_at,
            quantity=quantity,
            price=price,
            amount=amount,
            fee=fee,
            tax=tax,
            balance=balance,
            currency=currency,
            note=tx_name,
            is_fractional=is_fractional,
            raw_data={
                "row_raw": normalized_row,
                "transaction_name": tx_name,
                "symbol_name_raw": symbol_name_raw,
                "currency_code": currency_code,
                "amount_krw": amount_krw,
                "settlement_amount_krw": settlement_amount_krw,
                "foreign_amount": foreign_amount,
                "foreign_settlement_amount": foreign_settlement_amount,
                "cash_balance": cash_balance,
                "position_balance": position_balance,
            },
        )

    def _parse_legacy_row(self, row: list[str | None]) -> SamsungTransaction | None:
        normalized_row = [cell or "" for cell in row]
        if len(normalized_row) < 13:
            normalized_row.extend([""] * (13 - len(normalized_row)))

        date_txt = self._extract_date(normalized_row[0])
        if not date_txt:
            return None

        time_txt = self._extract_time(normalized_row[12]) or "00:00:00"
        transaction_at = datetime.strptime(f"{date_txt} {time_txt}", "%Y/%m/%d %H:%M:%S")

        tx_name = "".join(self._split_lines(normalized_row[1])).strip()
        symbol_name_raw = normalized_row[2].strip()

        quantity = self._first_numeric_value(normalized_row[3])
        price = self._first_numeric_value(normalized_row[4])
        amount_krw = self._first_numeric_value(normalized_row[5])
        settlement_amount_krw = self._first_numeric_value(normalized_row[6])
        fee = self._first_numeric_value(normalized_row[7])
        tax = self._first_numeric_value(normalized_row[8])
        position_balance = self._first_numeric_value(normalized_row[9])
        foreign_amount = self._first_numeric_value(normalized_row[10])
        foreign_settlement_amount = self._first_numeric_value(normalized_row[11])

        currency_code = ""
        if symbol_name_raw.startswith("USD "):
            currency_code = "USD"
        elif amount_krw == 0 and foreign_amount > 0:
            currency_code = "USD"

        transaction_type = self._map_transaction_type(tx_name)
        currency, amount = self._resolve_currency_and_amount(
            transaction_type=transaction_type,
            amount_krw=amount_krw,
            foreign_amount=foreign_amount,
            currency_code=currency_code,
        )

        symbol_name = self._normalize_symbol_name(symbol_name_raw)
        symbol_code = self._infer_symbol_code(symbol_name)
        is_fractional = "소수점" in tx_name

        return SamsungTransaction(
            transaction_type=transaction_type,
            symbol_name=symbol_name,
            symbol_code=symbol_code,
            transaction_at=transaction_at,
            quantity=quantity,
            price=price,
            amount=amount,
            fee=fee,
            tax=tax,
            balance=position_balance,
            currency=currency,
            note=tx_name,
            is_fractional=is_fractional,
            raw_data={
                "row_raw": normalized_row,
                "transaction_name": tx_name,
                "symbol_name_raw": symbol_name_raw,
                "currency_code": currency_code,
                "amount_krw": amount_krw,
                "settlement_amount_krw": settlement_amount_krw,
                "foreign_amount": foreign_amount,
                "foreign_settlement_amount": foreign_settlement_amount,
                "position_balance": position_balance,
            },
        )

    def _extract_date(self, value: str) -> str | None:
        date_line = self._first_line(value)
        if not date_line:
            return None

        # 셀 값이 `2025/06/09\n1` 형태이므로 첫 줄의 날짜만 사용
        match = re.search(r"\d{4}/\d{2}/\d{2}", date_line)
        return match.group(0) if match else None

    def _extract_time(self, value: str) -> str | None:
        line = self._first_line(value)
        if not line:
            return None

        match = re.search(r"\d{2}:\d{2}:\d{2}", line)
        return match.group(0) if match else None

    def _extract_transaction_name_and_symbol(self, value: str) -> tuple[str, str]:
        lines = self._split_lines(value)
        if not lines:
            return "", ""

        tx_name = lines[0]
        symbol_parts = lines[1:]

        # 거래명이 줄바꿈으로 잘린 경우를 복구한다.
        for end_idx in range(1, len(lines) + 1):
            candidate = "".join(lines[:end_idx])
            if self._contains_transaction_keyword(candidate):
                tx_name = candidate
                symbol_parts = lines[end_idx:]
                break

        symbol_name = " ".join(symbol_parts).strip()
        return tx_name.strip(), symbol_name

    def _map_transaction_type(self, tx_name: str) -> TransactionType:
        normalized = self._normalize_text(tx_name)

        if "외화매수" in normalized or "외화매도" in normalized:
            return TransactionType.EXCHANGE
        if "청약입고" in normalized:
            return TransactionType.BUY
        if "배당금입금" in normalized:
            return TransactionType.DIVIDEND
        if "세금출금" in normalized:
            return TransactionType.TAX
        if "매도" in normalized:
            return TransactionType.SELL
        if "매수" in normalized:
            return TransactionType.BUY
        if "입금" in normalized:
            return TransactionType.DEPOSIT
        if "출금" in normalized:
            return TransactionType.WITHDRAW
        return TransactionType.OTHER

    def _resolve_currency_and_amount(
        self,
        *,
        transaction_type: TransactionType,
        amount_krw: float,
        foreign_amount: float,
        currency_code: str,
    ) -> tuple[str, float]:
        currency = "KRW"
        amount = amount_krw

        if transaction_type == TransactionType.EXCHANGE:
            if foreign_amount > 0:
                return "USD", foreign_amount
            return "KRW", amount_krw

        if amount_krw == 0 and foreign_amount > 0:
            currency = currency_code if currency_code in {"USD", "EUR", "JPY", "CNY"} else "USD"
            amount = foreign_amount
        elif currency_code in {"USD", "EUR", "JPY", "CNY"} and foreign_amount > 0:
            currency = currency_code
            amount = foreign_amount
        elif currency_code in {"KRW", "USD", "EUR", "JPY", "CNY"}:
            currency = currency_code

        return currency, amount

    def _normalize_symbol_name(self, symbol_name: str) -> str:
        if not symbol_name:
            return ""

        normalized = re.sub(r"\s+", " ", symbol_name).strip()
        normalized = re.sub(r"^(USD|KRW)\s+", "", normalized)
        normalized = re.sub(r"(?<=[가-힣])\s+(?=[가-힣_])", "", normalized)
        return normalized

    def _infer_symbol_code(self, symbol_name: str) -> str:
        if not symbol_name:
            return ""
        if symbol_name == "USD":
            return "USD"

        code_candidate = symbol_name
        if "(" in symbol_name:
            code_candidate = symbol_name.split("(", 1)[0].strip()

        compact = code_candidate.replace(" ", "")
        if len(compact) == 6 and compact.isdigit():
            return compact

        upper_compact = compact.upper()
        if self._ASCII_TICKER_PATTERN.fullmatch(upper_compact):
            return upper_compact

        return symbol_name

    def _contains_transaction_keyword(self, value: str) -> bool:
        normalized = self._normalize_text(value)
        return any(keyword in normalized for keyword in self._TX_KEYWORDS)

    @staticmethod
    def _normalize_text(value: str) -> str:
        return (value or "").replace("\n", "").replace(" ", "")

    @staticmethod
    def _split_lines(value: str) -> list[str]:
        if not value:
            return []
        return [line.strip() for line in str(value).split("\n") if line and line.strip()]

    def _first_line(self, value: str) -> str:
        lines = self._split_lines(value)
        if not lines:
            return ""
        return lines[0]

    def _parse_dual_numeric_cell(self, value: str) -> tuple[float, float]:
        numbers = self._extract_numeric_values(value)
        if not numbers:
            return 0.0, 0.0
        if len(numbers) == 1:
            return numbers[0], 0.0
        return numbers[0], numbers[1]

    def _first_numeric_value(self, value: str) -> float:
        numbers = self._extract_numeric_values(value)
        if not numbers:
            return 0.0
        return numbers[0]

    def _parse_currency_cell(self, value: str) -> tuple[str, float]:
        lines = self._split_lines(value)
        currency = ""
        if lines and re.fullmatch(r"[A-Z]{3}", lines[0]):
            currency = lines[0]

        numbers = self._extract_numeric_values(value)
        foreign_amount = numbers[-1] if numbers else 0.0
        return currency, foreign_amount

    def _extract_numeric_values(self, value: str) -> list[float]:
        numbers: list[float] = []
        for line in self._split_lines(value):
            cleaned = line.replace(",", "").replace("−", "-")
            match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
            if not match:
                continue
            try:
                numbers.append(float(match.group(0)))
            except ValueError:  # pragma: no cover - 숫자 파싱 방어
                continue
        return numbers
