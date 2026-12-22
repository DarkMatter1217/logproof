"""Reading HDFS.log (local file or S3) with stable line IDs, replay timing, and Drain3 templates."""

import io

from botocore.response import StreamingBody

from logproof.replay import iter_raw_lines, replay
from logproof.templates import UNKNOWN_TEMPLATE, TemplateMinerCache


def test_line_ids_are_stable_file_positions(tmp_path):
    path = tmp_path / "x.log"
    path.write_text("a\r\nb\r\nc\r\nd\r\n", newline="")
    assert [i for i, _ in iter_raw_lines(path)] == [1, 2, 3, 4]
    # Starting in the middle still gives the same IDs to the same lines.
    assert list(iter_raw_lines(path, start=3)) == [(3, "c\r\n"), (4, "d\r\n")]
    assert list(iter_raw_lines(path, start=2, limit=2)) == [(2, "b\r\n"), (3, "c\r\n")]


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_replay_paces_lines_at_the_chosen_rate():
    fake = FakeClock()
    items = [(i, str(i)) for i in range(1, 6)]
    out = list(replay(iter(items), rate=10, clock=fake.clock, sleep=fake.sleep))
    assert out == items
    # 5 lines at 10 lines/s: the last one is due at t = 0.4 s.
    assert abs(fake.now - 0.4) < 1e-9


def test_replay_with_zero_rate_does_not_sleep():
    fake = FakeClock()
    list(replay(iter([(1, "a"), (2, "b")]), rate=0, clock=fake.clock, sleep=fake.sleep))
    assert fake.sleeps == []


def test_template_miner_groups_same_meaning_and_splits_different_meaning():
    miner = TemplateMinerCache()
    a = miner.add("PacketResponder 1 for block blk_1 terminating")
    b = miner.add("PacketResponder 2 for block blk_-9 terminating")
    c = miner.add("PacketResponder 0 for block blk_3 Interrupted.")
    assert a == b
    assert a != c
    assert miner.counts[a] == 2
    assert miner.match("PacketResponder 2 for block blk_77 terminating") == a
    assert miner.match("something never seen before at all") == UNKNOWN_TEMPLATE


# Reading HDFS.log from S3 gives the same lines and line IDs as the local file.


RAW = (b"081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_1 src: /10.0.0.1:1 dest: /10.0.0.2:50010\r\n"
       b"081109 203519 145 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: /a. blk_2\r\n"
       b"081109 203520 147 WARN dfs.FSDataset: Unexpected error trying to delete block blk_3\r\n")


class FakeS3:
    def __init__(self, content=RAW):
        self.content = content
        self.asked = None

    def get_object(self, Bucket, Key):
        self.asked = (Bucket, Key)
        return {"Body": StreamingBody(io.BytesIO(self.content), len(self.content))}


def test_s3_and_local_file_give_identical_lines_and_ids(tmp_path):
    path = tmp_path / "HDFS.log"
    path.write_bytes(RAW)
    s3 = FakeS3()
    from_s3 = list(iter_raw_lines("s3://my-bucket/HDFS_v1/HDFS.log", s3_client=s3))
    assert s3.asked == ("my-bucket", "HDFS_v1/HDFS.log")
    assert from_s3 == list(iter_raw_lines(path))
    assert [i for i, _ in from_s3] == [1, 2, 3] and from_s3[0][1].endswith("\r\n")
    assert list(iter_raw_lines("s3://b/k", start=2, limit=1, s3_client=FakeS3())) == list(iter_raw_lines(path, 2, 1))


def test_s3_lines_cut_across_download_chunks_are_put_back_together():
    # Lines are read 1 MiB at a time. Try every place the cut can fall in the first line and its \r\n.
    for padding in range(1024 * 1024 - 120, 1024 * 1024 + 2):
        content = b"x" * padding + b"\r\n" + RAW
        lines = [line for _, line in iter_raw_lines("s3://b/k", start=2, s3_client=FakeS3(content))]
        assert lines == RAW.decode().splitlines(keepends=True)
    # a last line without a line ending is kept
    assert [line for _, line in iter_raw_lines("s3://b/k", s3_client=FakeS3(b"a\r\nb"))] == ["a\r\n", "b"]
