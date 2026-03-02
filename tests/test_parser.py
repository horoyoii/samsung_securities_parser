from pathlib import Path

import pytest

from samsung_securities_parser import SamsungPdfParser
from samsung_securities_parser.enums import TransactionType

TEST_DIR = Path(__file__).parent
PDF_PATH = TEST_DIR / "samsung.pdf"


def _build_sample_table() -> list[list[str | None]]:
    return [
        [
            "거래일자",
            "거래명",
            "거래수량",
            "거래금액",
            "제세금/\n대출이자\n수수료/Fee",
            "현금잔액\n잔고수량/\n펀드평가금액",
            "상대계좌명",
            "변제금액",
            "통화코드",
            "외화정산금액",
            "처리점",
            "처리\n시간",
        ],
        [
            "거래번호",
            "종목명",
            "거래단가",
            "정산금액",
            None,
            None,
            "상대계좌번호",
            "신용/대출금",
            "외화거래금액",
            "외화예수금액",
            "처리자",
            None,
        ],
        [
            "2025/06/09\n1",
            "이체입금",
            "0\n0",
            "1,500,000\n1,500,000",
            "0\n0",
            "1,500,009\n0",
            "이영민\n케이뱅크",
            "0\n0",
            "0",
            "0\n0",
            "디지털업무팀",
            "09:42:20",
        ],
        [
            "2025/07/10\n1",
            "청약입고\n대신밸류리츠",
            "30\n5,000",
            "0\n0",
            "0\n0",
            "3\n30",
            "",
            "0\n0",
            "0",
            "0\n0",
            "디지털업무팀",
            "01:36:20",
        ],
        [
            "2025/06/12\n1",
            "미국(NASDAQ)주식매\n수\nUSD 애플",
            "2\n202.81",
            "0\n0",
            "0\n0",
            "0\n2",
            "",
            "0\n0",
            "USD\n405.62",
            "406.63\n682.18",
            "디지털업무팀",
            "08:12:39",
        ],
    ]


def test_parse_table_supports_multiline_date_and_two_line_header() -> None:
    parser = SamsungPdfParser()

    transactions, warnings = parser._parse_table(_build_sample_table())

    assert warnings == []
    assert len(transactions) == 3

    deposit_tx = transactions[0]
    assert deposit_tx.transaction_at.strftime("%Y/%m/%d %H:%M:%S") == "2025/06/09 09:42:20"
    assert deposit_tx.transaction_type == TransactionType.DEPOSIT

    ipo_listing_tx = transactions[1]
    assert ipo_listing_tx.transaction_type == TransactionType.BUY
    assert ipo_listing_tx.symbol_name == "대신밸류리츠"

    us_tx = transactions[2]
    assert us_tx.transaction_type == TransactionType.BUY
    assert us_tx.symbol_name == "애플"
    assert us_tx.currency == "USD"
    assert us_tx.amount == pytest.approx(405.62)


def test_parse_account_info_with_spaced_customer_name_label() -> None:
    parser = SamsungPdfParser()
    text = "계좌번호 7113414972-01 종합(평생혜택)\n고 객 명 이영민"

    info = parser._parse_account_info(text)

    assert info["number"] == "7113414972-01"
    assert info["name"] == "이영민"


@pytest.mark.skipif(not PDF_PATH.exists(), reason=f"Samsung PDF file not found at {PDF_PATH}")
def test_samsung_pdf_parser_integration() -> None:
    password = "931027"
    parser = SamsungPdfParser()

    with PDF_PATH.open("rb") as file_obj:
        result = parser.parse(file_obj.read(), password)

    assert result.account_number
    assert len(result.transactions) > 0
    assert any(tx.transaction_type in {TransactionType.BUY, TransactionType.SELL} for tx in result.transactions)

    for tx in result.transactions:
        assert "\n" not in (tx.symbol_name or "")
        assert "\n" not in (tx.note or "")
