"""Reading HDFS.log from S3 gives the same lines and line IDs as the local file."""

import io

from logproof.replay import iter_raw_lines, split_lines

RAW = (b"081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_1 src: /10.0.0.1:1 dest: /10.0.0.2:50010\r\n"
       b"081109 203519 145 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: /a. blk_2\r\n"
       b"081109 203520 147 WARN dfs.FSDataset: Unexpected error trying to delete block blk_3\r\n")


class FakeS3:
    def __init__(self):
        self.asked = None

    def get_object(self, Bucket, Key):
        self.asked = (Bucket, Key)
        return {"Body": io.BytesIO(RAW)}


def test_s3_and_local_file_give_identical_lines_and_ids(tmp_path):
    path = tmp_path / "HDFS.log"
    path.write_bytes(RAW)
    s3 = FakeS3()
    from_s3 = list(iter_raw_lines("s3://my-bucket/HDFS_v1/HDFS.log", s3_client=s3))
    assert s3.asked == ("my-bucket", "HDFS_v1/HDFS.log")
    assert from_s3 == list(iter_raw_lines(path))
    assert [i for i, _ in from_s3] == [1, 2, 3] and from_s3[0][1].endswith("\r\n")
    assert list(iter_raw_lines("s3://b/k", start=2, limit=1, s3_client=FakeS3())) == list(iter_raw_lines(path, 2, 1))


def test_lines_cut_across_chunks_are_put_back_together():
    for size in (1, 7, 50, 10_000):
        assert list(split_lines(io.BytesIO(RAW), chunk_size=size)) == RAW.decode().splitlines(keepends=True)
    # a last line without a line ending is kept
    assert list(split_lines(io.BytesIO(b"a\r\nb"), chunk_size=2)) == ["a\r\n", "b"]
