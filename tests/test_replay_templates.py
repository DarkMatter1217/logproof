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
