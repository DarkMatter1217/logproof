"""Every checker rule has at least one passing and one failing case (NFR3)."""

from datetime import datetime

import pytest

from logproof.check.checker import EvidenceLine, check_claim


def _t(sec: int) -> datetime:
    return datetime(2008, 11, 9, 20, 39, sec)


SESSION = {
    ln.line_id: ln
    for ln in [
        EvidenceLine(101, _t(28), "INFO", "dfs.FSNamesystem",
                     "BLOCK* NameSystem.allocateBlock: /user/root/rand/part-00327. blk_76"),
        EvidenceLine(102, _t(28), "INFO", "dfs.DataNode$DataXceiver",
                     "Receiving block blk_76 src: /10.251.105.189:56560 dest: /10.251.105.189:50010"),
        EvidenceLine(103, _t(28), "INFO", "dfs.DataNode$DataXceiver",
                     "Receiving block blk_76 src: /10.251.43.21:43015 dest: /10.251.43.21:50010"),
        EvidenceLine(104, _t(32), "INFO", "dfs.DataNode$DataXceiver",
                     "writeBlock blk_76 received exception java.io.IOException: Could not read from stream"),
        EvidenceLine(105, _t(40), "WARN", "dfs.PendingReplicationMonitor",
                     "PendingReplicationMonitor timed out block blk_76"),
    ]
}


def verdict(claim, cited=None, mode="cited"):
    return check_claim(claim, cited, SESSION, mode=mode)


def failed_rules(result):
    return {r.rule for r in result.failures()}


# R1 citations -------------------------------------------------------------

def test_r1_citations_pass():
    assert verdict("Block blk_76 was allocated.", [101]).supported


def test_r1_citations_fail_when_line_not_in_session():
    res = verdict("Block blk_76 was allocated.", [999])
    assert res.verdict == "unsupported"
    assert "R1_citations" in failed_rules(res)


def test_r1_citations_fail_when_nothing_cited():
    assert "R1_citations" in failed_rules(verdict("Block blk_76 was allocated.", []))


# R2 entities --------------------------------------------------------------

def test_r2_block_id_pass_and_fail():
    assert verdict("Block blk_76 was allocated.", [101]).supported
    res = verdict("Block blk_99 was allocated.", [101])
    assert "R2_block_id" in failed_rules(res)


def test_r2_block_id_does_not_match_a_longer_id():
    assert "R2_block_id" in failed_rules(verdict("Block blk_7 was allocated.", [101]))


def test_r2_node_pass_and_fail():
    assert verdict("Node 10.251.105.189 was receiving the block.", [102]).supported
    assert "R2_node" in failed_rules(verdict("Node 10.9.9.9 was receiving the block.", [102]))


def test_r2_node_must_be_in_the_cited_lines_not_just_the_session():
    # 10.251.43.21 is in line 103, but only line 102 is cited.
    assert "R2_node" in failed_rules(verdict("Node 10.251.43.21 was receiving the block.", [102]))


def test_r2_exception_pass_and_fail():
    assert verdict("The write hit an IOException.", [104]).supported
    assert "R2_exception" in failed_rules(verdict("The write hit a SocketTimeoutException.", [104]))


def test_r2_level_pass_and_fail():
    assert verdict("A WARN line reports that replication timed out.", [105]).supported
    assert "R2_level" in failed_rules(verdict("An ERROR line reports that replication timed out.", [105]))


def test_r2_component_pass_and_fail():
    assert verdict("The PendingReplicationMonitor timed out the block.", [105]).supported
    assert "R2_component" in failed_rules(verdict("The DataBlockScanner timed out the block.", [105]))


def test_r2_line_reference_pass_and_fail():
    assert verdict("Line 104 shows the write exception.", [104]).supported
    assert "R2_line_ref" in failed_rules(verdict("Line 4242 shows the write exception.", [104]))


def test_r2_number_pass_and_fail():
    assert verdict("The block was being received on port 50010.", [102]).supported
    assert "R2_number" in failed_rules(verdict("The block was being received on port 50020.", [102]))


# R3 events ----------------------------------------------------------------

def test_r3_event_pass_and_fail():
    assert verdict("Replication of the block timed out.", [105]).supported
    res = verdict("The block was deleted.", [101])
    assert "R3_event" in failed_rules(res)


def test_r3_unsupported_root_cause_is_rejected():
    res = verdict("The write failed because the disk was full.", [104])
    assert res.verdict == "unsupported"
    assert any("disk" in r.detail for r in res.failures())


# R4 absence ---------------------------------------------------------------

def test_r4_absence_pass():
    res = verdict("The block was never deleted.", [104])
    assert res.supported
    assert any(r.rule == "R4_absence" and r.passed for r in res.results)


def test_r4_absence_fail_when_session_shows_it():
    res = verdict("The block was never received by any node.", [104])
    assert "R4_absence" in failed_rules(res)


# R5 order -----------------------------------------------------------------

def test_r5_order_pass():
    assert verdict("The block was allocated before the write exception.", [101, 104]).supported


def test_r5_order_fail_when_reversed():
    res = verdict("The write exception happened before the block was allocated.", [101, 104])
    assert "R5_order" in failed_rules(res)


def test_r5_order_leading_after_clause():
    assert verdict("After the write failed, replication timed out.", [104, 105]).supported
    res = verdict("After replication timed out, the write failed.", [104, 105])
    assert "R5_order" in failed_rules(res)


# R6 times -----------------------------------------------------------------

def test_r6_time_pass_and_fail():
    assert verdict("The write exception was logged at 20:39:32.", [104]).supported
    assert "R6_time" in failed_rules(verdict("The write exception was logged at 21:00:00.", [104]))


def test_r6_date_pass_and_fail():
    assert verdict("The write exception was logged on 2008-11-09.", [104]).supported
    assert "R6_date" in failed_rules(verdict("The write exception was logged on 2008-11-10.", [104]))


def test_r6_duration_pass_and_fail():
    assert verdict("The exception came about 4 seconds after the block was received.", [102, 104]).supported
    res = verdict("The exception came about 10 minutes after the block was received.", [102, 104])
    assert "R6_duration" in failed_rules(res)


# R7 counts ----------------------------------------------------------------

def test_r7_count_pass_and_fail():
    assert verdict("The block was being received on two datanodes.", [102, 103]).supported
    assert "R7_count" in failed_rules(verdict("The block was being received on three datanodes.", [102, 103]))


def test_r7_count_of_exceptions():
    assert verdict("The session has 1 exception.", [104]).supported
    assert "R7_count" in failed_rules(verdict("The session has 3 exceptions.", [104]))


# Verdicts and modes -------------------------------------------------------

def test_failed_is_backed_by_any_line_that_shows_trouble():
    assert verdict("Replication of the block failed when it timed out.", [105]).supported
    assert "R3_event" in failed_rules(verdict("The allocation failed.", [101]))


def test_phrase_with_built_in_negation_is_not_an_absence_claim():
    session = dict(SESSION)
    session[106] = EvidenceLine(106, _t(50), "INFO", "dfs.FSNamesystem",
                                "BLOCK* NameSystem.addStoredBlock: addStoredBlock request received for blk_76 "
                                "on 10.251.43.21:50010 size 67108864 But it does not belong to any file.")
    res = check_claim("The block no longer belonged to any file.", [106], session)
    assert res.supported, res.reasons()


def _with_line(line_id, text, level="WARN", component="dfs.FSDataset"):
    session = dict(SESSION)
    session[line_id] = EvidenceLine(line_id, _t(55), level, component, text)
    return session


def test_not_inside_a_concept_phrase_does_not_negate_the_next_concept():
    # "not found" happened; its "not" must not turn "volumeMap" into an absence claim.
    session = _with_line(107, "Unexpected error trying to delete block blk_76. BlockInfo not found in volumeMap.")
    for claim in ("The deletion failed because the BlockInfo was not found in the volumeMap.",
                  "The deletion failed because the block was missing from the volumeMap."):
        res = check_claim(claim, [107], session)
        assert res.supported, (claim, res.reasons())
        assert not any(r.rule == "R4_absence" for r in res.results)


def test_real_absence_claim_is_still_caught_next_to_a_built_in_negation():
    session = _with_line(107, "Unexpected error trying to delete block blk_76. BlockInfo not found in volumeMap.")
    res = check_claim("The BlockInfo was not found and the block was not deleted.", [107], session)
    assert "R4_absence" in failed_rules(res)


def test_disk_cause_in_any_word_order_needs_disk_evidence():
    for claim in ("The write failed because of a full disk.",
                  "The write likely failed due to a failing disk on the datanode.",
                  "The disk was full when the write failed."):
        assert "R3_event" in failed_rules(verdict(claim, [104])), claim
    session = _with_line(108, "writeBlock blk_76 received exception java.io.IOException: No space left on device",
                         level="INFO", component="dfs.DataNode$DataXceiver")
    assert check_claim("The write failed because of a full disk.", [108], session).supported


def test_could_not_means_tried_and_went_wrong_not_absent():
    session = _with_line(107, "Unexpected error trying to delete block blk_76. BlockInfo not found in volumeMap.")
    res = check_claim("The block could not be fully deleted because its BlockInfo was missing from the volumeMap.",
                      [107], session)
    assert res.supported, res.reasons()
    # a deletion line with no trouble on it does not back "could not be deleted"
    session = _with_line(109, "BLOCK* NameSystem.delete: blk_76 is added to invalidSet of 10.251.43.21:50010",
                         level="INFO", component="dfs.FSNamesystem")
    res = check_claim("The block could not be deleted.", [109], session)
    assert "R3_event" in failed_rules(res)


def test_other_wordings_of_not_found_are_the_same_event():
    session = _with_line(107, "Unexpected error trying to delete block blk_76. BlockInfo not found in volumeMap.")
    for claim in ("The deletion failed due to the BlockInfo not being found in the volumeMap.",
                  "The deletion failed because the BlockInfo was no longer found in the volumeMap.",
                  "The cleanup ended with a warning about a missing volume map entry during deletion."):
        res = check_claim(claim, [107], session)
        assert res.supported, (claim, res.reasons())
        assert "R3_event" in failed_rules(check_claim(claim, [101], session)), claim


def test_duration_before_after_is_still_an_order_claim():
    claim = "About 4 seconds after the block was allocated, the write failed with an exception."
    assert verdict(claim, [101, 104]).supported
    swapped = "About 4 seconds after the write failed with an exception, the block was allocated."
    assert "R5_order" in failed_rules(verdict(swapped, [101, 104]))


def test_number_words_up_to_ten_are_checked_as_durations():
    assert verdict("The write failed four seconds after the block was allocated.", [101, 104]).supported
    assert "R6_duration" in failed_rules(verdict("The write failed six seconds after the block was allocated.", [101, 104]))


def test_receiving_lines_show_a_write():
    assert verdict("The block was written to a datanode.", [102]).supported
    assert "R3_event" in failed_rules(verdict("The block was written to a datanode.", [105]))


def test_because_starts_a_new_clause_for_negation():
    # "not" belongs to "deleted"; the exception after "because" is a positive claim
    assert verdict("The block was not deleted because of an exception.", [104]).supported
    session = _with_line(109, "BLOCK* NameSystem.delete: blk_76 is added to invalidSet of 10.251.43.21:50010",
                         level="INFO", component="dfs.FSNamesystem")
    assert "R4_absence" in failed_rules(check_claim("The block was not deleted because of an exception.", [104], session))


def test_fsdataset_lines_count_as_datanode_evidence():
    session = _with_line(110, "Deleting block blk_76 file /mnt/hadoop/dfs/data/current/subdir12/blk_76",
                         level="INFO", component="dfs.FSDataset")
    assert check_claim("The block file was deleted on the DataNode.", [110], session).supported
    assert "R2_component" in failed_rules(check_claim("The NameNode deleted the block file.", [110], session))


def test_node_count_can_come_from_the_lines_of_one_concept():
    session = {
        ln.line_id: ln
        for ln in [
            EvidenceLine(1, _t(1), "INFO", "dfs.DataNode", "10.250.4.4:50010 Served block blk_9 to /10.250.7.7"),
            EvidenceLine(2, _t(2), "INFO", "dfs.DataNode", "10.250.5.5:50010 Served block blk_9 to /10.250.8.8"),
        ] + [
            EvidenceLine(2 + i, _t(3), "INFO", "dfs.FSNamesystem",
                         f"BLOCK* NameSystem.delete: blk_9 is added to invalidSet of 10.250.{i}.{i}:50010")
            for i in (1, 2, 3)
        ]
    }
    # 7 nodes in the session, 4 on the served lines, 3 on the invalidSet lines
    claim = "The block was served to clients and marked invalid on {} datanodes."
    assert check_claim(claim.format("three"), None, session, mode="session").supported
    assert "R7_count" in failed_rules(check_claim(claim.format("five"), None, session, mode="session"))


def test_causes_the_log_never_shows_are_not_accepted():
    for claim in ("The write failed because of a race condition.",
                  "The write failed, which points to a data integrity issue.",
                  "The write failed due to resource exhaustion."):
        assert "R3_event" in failed_rules(verdict(claim, [104])), claim
    session = _with_line(111, "writeBlock blk_76 received exception java.io.IOException: checksum error")
    assert check_claim("The write failed with a checksum error.", [111], session).supported


def test_count_uses_the_concepts_the_claim_names():
    # Lines 104 (exception) and 105 (timed out) both show the block failing.
    assert verdict("The block failed 2 times without a restart.", [104]).supported
    assert "R7_count" in failed_rules(verdict("The block failed 3 times without a restart.", [104]))


def test_order_adverb_pointing_back_is_skipped_not_failed():
    res = verdict("Replication of the block subsequently timed out.", [105])
    assert res.supported
    assert not any(r.rule == "R5_order" for r in res.results)


def test_datanode_is_backed_by_a_node_ip():
    assert verdict("The DataNode 10.251.105.189 was receiving the block.", [102]).supported


def test_replica_count_uses_nodes_on_the_lines_the_claim_talks_about():
    # Whole session names 3 nodes; the two receiving lines name 2.
    assert verdict("The block was being received on two replicas.", None, mode="session").supported


def test_absence_of_replication_is_judged_on_replication_lines_only():
    # The receiving lines back a positive "replicated" claim, but they are not
    # a replication status update, so "no replication update" holds.
    assert verdict("The block was replicated to two datanodes.", [102, 103]).supported
    no_monitor = {k: v for k, v in SESSION.items() if k != 105}
    assert check_claim("There is no replication status update for the block.", [102], no_monitor).supported
    # with the PendingReplicationMonitor line in the session the claim is wrong
    assert "R4_absence" in failed_rules(verdict("There is no replication status update for the block.", [102]))


def test_rather_than_negates():
    assert verdict("Line 101 is an INFO line, a normal allocation rather than a deletion.", [101]).supported


def test_claim_with_nothing_checkable_is_unverifiable():
    assert verdict("This suggests a transient issue.", [104]).verdict == "unverifiable"


def test_session_mode_uses_all_lines_and_needs_no_citations():
    assert verdict("The write failed with an IOException.", None, mode="session").supported
    assert verdict("Memory pressure caused the failure.", None, mode="session").verdict == "unsupported"


def test_unknown_mode_raises():
    with pytest.raises(ValueError):
        verdict("x", [101], mode="other")
