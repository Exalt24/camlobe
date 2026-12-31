"""The seller's lot sheet: which lot of which SKU expires when. A sheet that cannot be read in full is not used at all, since
a skipped row would be stock nobody is warned about."""
from datetime import date

import pytest

from catalog.wholesale.lots import Lot, LotSheetError, read_lots


def sheet(tmp_path, text, name="lots.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_rows_are_read_by_column_name_in_any_order_and_blank_lines_are_skipped(tmp_path):
    path = sheet(tmp_path, "Units,SKU,Expiration Date,Lot\n24,BM-TRAIL-8,2027-03-05,L77\n\n6,CV-SOAP,2027-01-31,\n")
    assert read_lots(path) == [Lot("BM-TRAIL-8", "L77", date(2027, 3, 5), 24), Lot("CV-SOAP", "", date(2027, 1, 31), 6)]


def test_two_rows_of_one_lot_are_added_up(tmp_path):
    path = sheet(tmp_path, "sku,lot,expires,units\nA,L1,2027-03-05,10\nA,L1,2027-03-05,5\nA,L2,2027-03-05,1\n")
    assert read_lots(path) == [Lot("A", "L1", date(2027, 3, 5), 15), Lot("A", "L2", date(2027, 3, 5), 1)]


@pytest.mark.parametrize(
    "row, why",
    [
        (",L1,2027-03-05,4", "no SKU"),
        ("A,L1,03/05/2027,4", "YYYY-MM-DD"),  # 3 May or 5 March is not a guess to make
        ("A,L1,2027-02-30,4", "YYYY-MM-DD"),
        ("A,L1,,4", "YYYY-MM-DD"),
        ("A,L1,20270305,4", "YYYY-MM-DD"),  # a form Python would read: the sheet has one format
        ("A,L1,2027-03-05,-4", "whole number"),
        ("A,L1,2027-03-05,4.5", "whole number"),
        ("A,L1,2027-03-05,", "whole number"),
    ],
)
def test_a_row_that_cannot_be_read_stops_the_sheet_and_names_the_line(tmp_path, row, why):
    path = sheet(tmp_path, f"sku,lot,expires,units\nB,L0,2027-03-05,1\n{row}\n")
    with pytest.raises(LotSheetError, match=why) as err:
        read_lots(path)
    assert "line 3" in str(err.value)


def test_a_missing_or_doubled_column_and_an_empty_file_are_refused(tmp_path):
    with pytest.raises(LotSheetError, match="expires"):
        read_lots(sheet(tmp_path, "sku,lot,units\nA,L1,4\n"))
    with pytest.raises(LotSheetError, match="two columns"):
        read_lots(sheet(tmp_path, "sku,lot,expires,expiration date,units\n"))
    with pytest.raises(LotSheetError, match="empty"):
        read_lots(sheet(tmp_path, ""))


def test_one_lot_with_two_dates_is_refused(tmp_path):
    path = sheet(tmp_path, "sku,lot,expires,units\nA,L1,2027-03-05,10\nA,L1,2027-04-05,5\n")
    with pytest.raises(LotSheetError, match="two expiry dates"):
        read_lots(path)
