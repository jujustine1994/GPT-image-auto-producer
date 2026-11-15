from pathlib import Path

from jobs import READY, SKIPPED, Job
from scheduler import Scheduler


def job(tag, status=READY, row=0):
    return Job(row_index=row, md_path=Path("C:/x/cg.md"), out_dir=Path("C:/x/out"),
               tag=tag, prompt="p", status=status)


def sched(tabs=2, delay=30):
    return Scheduler(tabs=tabs, delay_min=delay, delay_max=delay, limit_wait_min=60)


def test_picks_first_ready_in_row_order():
    jobs = [job("a", SKIPPED), job("b"), job("c")]
    assert sched().next_job(jobs, 0).tag == "b"


def test_random_order_only_picks_eligible_jobs_without_repeats():
    import random
    s = sched(tabs=10, delay=0)
    s.random_order = True
    s.rng = random.Random(0)
    jobs = [job("excluded", SKIPPED), job("a"), job("b"), job("c", row=1)]
    picked = []
    for _ in range(3):
        chosen = s.next_job(jobs, 0)
        picked.append(chosen.tag)
        s.on_done(chosen.key)
    assert picked == ["b", "c", "a"]
    assert s.next_job(jobs, 0) is None


def test_random_order_preserves_delay_pause_and_priority():
    s = sched()
    s.random_order = True
    jobs = [job("a"), job("b")]
    s.on_sent(jobs[0].key, 100)
    assert s.next_job(jobs, 129, priority_keys={jobs[1].key}) is None
    s.paused = True
    assert s.next_job(jobs, 130, priority_keys={jobs[1].key}) is None
    s.paused = False
    assert s.next_job(jobs, 130, priority_keys={jobs[1].key}).tag == "b"


def test_respects_tab_limit():
    s, jobs = sched(tabs=2), [job("a"), job("b"), job("c")]
    s.on_started(jobs[0].key)
    s.on_started(jobs[1].key)
    assert s.next_job(jobs, 0) is None


def test_running_job_not_repicked():
    s, jobs = sched(), [job("a"), job("b")]
    s.on_started(jobs[0].key)
    assert s.next_job(jobs, 0).tag == "b"


def test_global_send_delay():
    s, jobs = sched(), [job("a"), job("b")]
    s.on_started(jobs[0].key)
    s.on_sent(jobs[0].key, 100)
    assert s.next_job(jobs, 129) is None
    assert s.next_job(jobs, 130).tag == "b"


def test_failed_not_redispatched_this_run():
    s, jobs = sched(), [job("a"), job("b")]
    s.on_started(jobs[0].key)
    s.on_failed(jobs[0].key, "refused")
    assert s.failed_this_run == {jobs[0].key: "refused"}
    assert s.next_job(jobs, 0).tag == "b"


def test_done_not_redispatched_this_run():
    s, jobs = sched(), [job("a"), job("b")]
    s.on_started(jobs[0].key)
    s.on_done(jobs[0].key)
    assert s.next_job(jobs, 0).tag == "b"


def test_limit_pauses_dispatch_but_keeps_inflight():
    s, jobs = sched(), [job("a"), job("b"), job("c")]
    s.on_started(jobs[0].key)
    s.on_started(jobs[1].key)
    s.on_limit(jobs[1].key, now=1000, reset_at=None)
    assert s.running == {jobs[0].key}
    assert jobs[1].key not in s.failed_this_run
    assert s.next_job(jobs, 1000 + 3599) is None
    assert s.next_job(jobs, 1000 + 3600).tag == "b"
    assert s.limit_until is None


def test_limit_reset_buffer():
    s = sched()
    s.on_limit("k", now=1000, reset_at=5000)
    assert s.limit_until == 5120


def test_resume_now_clears_limit():
    s, jobs = sched(), [job("a")]
    s.on_limit("k", now=0, reset_at=None)
    s.resume_now()
    assert s.next_job(jobs, 1).tag == "a"


def test_paused_blocks_dispatch():
    s, jobs = sched(), [job("a")]
    s.paused = True
    assert s.next_job(jobs, 0) is None


def test_idle_when_only_skipped_or_failed_left():
    s, jobs = sched(), [job("a", SKIPPED), job("b")]
    assert not s.is_idle(jobs)
    s.on_started(jobs[1].key)
    assert not s.is_idle(jobs)
    s.on_failed(jobs[1].key, "timeout")
    assert s.is_idle(jobs)


def test_base_unlock_after_rebuild():
    s = sched()
    first = [job("base"), job("diff", SKIPPED)]
    s.on_started(first[0].key)
    s.on_done(first[0].key)
    rebuilt = [job("base", SKIPPED), job("diff")]
    assert s.next_job(rebuilt, 0).tag == "diff"
