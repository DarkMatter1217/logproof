from datetime import datetime

import pytest

from logproof.hdfs import (
    ParseError,
    extract_block_id,
    mask_content,
    parse_line,
    parse_ts,
)

RAW = (
    "081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block "
    "blk_-1608999687919862906 src: /10.250.19.102:54106 dest: /10.250.19.102:50010\r\n"
)


def test_parse_line_splits_header_and_message():
    line = parse_line(1, RAW)
    assert line.line_id == 1
    assert line.ts == datetime(2008, 11, 9, 20, 35, 18)
    assert line.pid == 143
    assert line.level == "INFO"
    assert line.component == "dfs.DataNode$DataXceiver"
    assert line.content.startswith("Receiving block blk_-1608999687919862906")
    assert line.block_id == "blk_-1608999687919862906"


def test_parse_line_strips_windows_line_ending():
    assert not parse_line(1, RAW).content.endswith(("\r", "\n"))


def test_parse_line_keeps_colons_inside_the_message():
    raw = "081109 214043 2561 WARN dfs.DataNode$DataXceiver: 10.251.30.6:50010:Got exception while serving blk_-2918118818249673980 to /10.251.90.64:\r\n"
    line = parse_line(7, raw)
    assert line.component == "dfs.DataNode$DataXceiver"
    assert line.content.startswith("10.251.30.6:50010:Got exception")
    assert line.level == "WARN"


def test_parse_line_rejects_bad_layout():
    with pytest.raises(ParseError):
        parse_line(3, "not a log line\n")


def test_parse_line_rejects_line_without_block_id():
    with pytest.raises(ParseError):
        parse_line(3, "081109 203518 143 INFO dfs.DataNode: nothing here\n")


def test_parse_ts():
    assert parse_ts("081111", "111628") == datetime(2008, 11, 11, 11, 16, 28)


def test_extract_block_id_handles_negative_ids():
    assert extract_block_id("Deleting block blk_-42 file /x") == "blk_-42"
    assert extract_block_id("Verification succeeded for blk_99") == "blk_99"
    assert extract_block_id("no block") is None


def test_mask_content_masks_ids_ips_paths_and_numbers():
    masked = mask_content(
        "Received block blk_-1 of size 67108864 from /10.251.42.84"
    )
    assert masked == "Received block <BLK> of size <NUM> from <IP>"
    assert mask_content("Deleting block blk_5 file /mnt/hadoop/dfs/data/current/blk_5") == (
        "Deleting block <BLK> file <PATH>"
    )


def test_mask_content_keeps_words_that_carry_meaning():
    assert mask_content("PacketResponder 1 for block blk_7 Interrupted.") == (
        "PacketResponder <NUM> for block <BLK> Interrupted."
    )
