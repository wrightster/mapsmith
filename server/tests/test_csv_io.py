"""CSV header strictness + builder dedup-on-read, denorm-on-write."""
from __future__ import annotations

import pytest

from server.schema import csv_io


def test_round_trip_preserves_columns():
    text = (
        "lot_id,lot_number,acres,status,builder_name,builder_short,"
        "builder_contact,builder_address,builder_phone,builder_email,builder_color,builder_border\n"
        "1,1,0.5,available,Acme,Acme,Bob,123 Main,555-1212,bob@acme.com,#ff0000,#aa0000\n"
        "2,2,0.6,sold,Acme,Acme,Bob,123 Main,555-1212,bob@acme.com,#ff0000,#aa0000\n"
    )
    parsed = csv_io.read(text)
    assert len(parsed.rows) == 2
    assert len(parsed.builders) == 1
    assert parsed.builders[0].name == "Acme"
    assert parsed.builders[0].lots == ["1", "2"]
    out = csv_io.write(parsed.rows)
    assert out.strip() == text.strip()


def test_invalid_header_raises():
    text = "wrong_header,col1,col2\n1,2,3\n"
    with pytest.raises(csv_io.CSVError):
        csv_io.read(text)


def test_invalid_status_raises():
    text = (
        "lot_id,lot_number,acres,status,builder_name,builder_short,"
        "builder_contact,builder_address,builder_phone,builder_email,builder_color,builder_border\n"
        "1,1,,wibble,,,,,,,,\n"
    )
    with pytest.raises(csv_io.CSVError):
        csv_io.read(text)


def test_empty_status_accepted():
    text = (
        "lot_id,lot_number,acres,status,builder_name,builder_short,"
        "builder_contact,builder_address,builder_phone,builder_email,builder_color,builder_border\n"
        "1,1,,,,,,,,,,\n"
    )
    parsed = csv_io.read(text)
    assert parsed.rows[0].status == ""
