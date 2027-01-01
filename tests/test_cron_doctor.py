import contextlib
import getpass
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "skills" / "hermes-cron" / "scripts" / "cron-doctor.py"


def job(**overrides):
    value = {
        "id": "daily",
        "name": "Daily summary",
        "enabled": True,
        "state": "scheduled",
        "schedule": {"kind": "cron", "expr": "0 9 * * 1-5"},
        "next_run_at": "2099-01-01T09:00:00+00:00",
        "deliver": "telegram:-1001:7",
        "last_status": "ok",
    }
    value.update(overrides)
    return value


def datetime_iso(offset_seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def load_doctor():
    """The doctor as a module, for checks that need a condition a separate process cannot be given."""
    spec = importlib.util.spec_from_file_location("cron_doctor", SCRIPT)
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    return doctor


class CronDoctorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        (self.home / "cron").mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def stamp(self, name, text):
        (self.home / "cron" / name).write_text(text, encoding="utf-8")

    def write_jobs(self, jobs):
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")

    def run_doctor(self, jobs, *arguments, heartbeat=None, environment=None, write=True):
        if write:
            self.write_jobs(jobs)
        now = time.time()
        if heartbeat is not False:
            self.stamp("ticker_heartbeat", heartbeat or f"{now} {os.getpid()}")
            self.stamp("ticker_last_success", str(now))
        # The suite may run in the terminal of a supervised gateway, whose own marks choose the home.
        clean = {name: value for name, value in os.environ.items() if not name.startswith("HERMES_")}
        env = clean | {"HERMES_HOME": str(self.home)} | (environment or {})
        if "HERMES_BIN" not in (environment or {}):
            arguments = ("--no-builtin", *arguments)
        return subprocess.run([sys.executable, str(SCRIPT), *arguments], env=env, text=True,
                              capture_output=True, encoding="utf-8")

    def payload(self, *args, **kwargs):
        result = self.run_doctor(*args, "--json", **kwargs)
        self.assertNotIn("Traceback", result.stderr)
        return result, json.loads(result.stdout)

    def executions_db(self, rows=(), incidents=(), incident_columns=None):
        connection = sqlite3.connect(self.home / "cron" / "executions.db")
        connection.execute("create table executions (id text, job_id text, status text, claimed_at text, "
                           "started_at text, finished_at text, error text, delivery_outcome text)")
        if incident_columns is None:
            connection.execute("create table cron_incidents (id text, job_id text, error_sig text, state text, "
                               "error text, first_seen_at text, last_seen_at text)")
            connection.executemany("insert into cron_incidents values (?, ?, ?, ?, ?, ?, ?)", incidents)
        elif incident_columns:
            connection.execute(f"create table cron_incidents ({incident_columns})")
        connection.executemany("insert into executions values (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        connection.commit()
        connection.close()

    # --- basics ---------------------------------------------------------------------------------

    def test_healthy_job_is_zero_and_json(self):
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["jobs"][0]["state"], "enabled")

    def test_home_without_a_cron_store_is_exit_two(self):
        elsewhere = self.home / "not-a-hermes-home"
        elsewhere.mkdir()
        result, data = self.payload([], write=False, environment={"HERMES_HOME": str(elsewhere)})
        self.assertEqual(result.returncode, 2)
        self.assertIn("no Hermes cron store here", data["error"])

    def test_new_install_without_jobs_file_has_zero_jobs(self):
        """Hermes writes jobs.json with the first job, so its absence on a new install is not a fault. The
        other checks must still run: a stale ticker is a finding even when there is nothing to fire yet."""
        result, data = self.payload([], write=False)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(data["summary"]["total"], 0)
        self.assertIn("no jobs.json yet", " ".join(data["notes"]))
        self.assertIn("0 total", self.run_doctor([], write=False).stdout)
        result, data = self.payload([], write=False, heartbeat=f"{time.time() - 3600} 1")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("stale heartbeat", " ".join(data["findings"]))
        self.assertEqual(self.run_doctor([], "--job", "nope", write=False).returncode, 3)

    def default_home(self, suffix=""):
        """Environment without HERMES_HOME, with the user's directories inside the temporary one."""
        user = self.home / "user"
        if os.name == "nt":
            home = user / "AppData" / "Local" / f"hermes{suffix}"
        else:
            home = user / f".hermes{suffix}"
        (home / "cron").mkdir(parents=True)
        (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job(id="default-home")]}), encoding="utf-8")
        environment = dict(os.environ, HOME=str(user), USERPROFILE=str(user), HERMES_DATA_DIR_SUFFIX=suffix,
                           LOCALAPPDATA=str(user / "AppData" / "Local"))
        for name in ("HERMES_HOME", "HERMES_DIR"):
            environment.pop(name, None)
        return environment

    def jobs_read_with(self, environment):
        result = subprocess.run([sys.executable, str(SCRIPT), "--json", "--no-builtin"], env=environment,
                                text=True, capture_output=True, encoding="utf-8")
        return [item["id"] for item in json.loads(result.stdout).get("jobs", [])]

    def test_default_home_is_the_one_hermes_uses(self):
        """Without HERMES_HOME: %LOCALAPPDATA%\\hermes on Windows, ~/.hermes elsewhere (hermes_constants.py)."""
        environment = self.default_home()
        self.assertEqual(self.jobs_read_with(environment), ["default-home"])
        self.assertEqual(self.jobs_read_with(dict(environment, HERMES_HOME="  ")), ["default-home"])

    def test_default_home_takes_the_data_dir_suffix(self):
        self.assertEqual(self.jobs_read_with(self.default_home("-beta")), ["default-home"])

    def test_hermes_home_expands_variables_as_hermes_does(self):
        self.write_jobs([job(id="expanded")])
        environment = dict(os.environ, CRON_TEST_ROOT=str(self.home), HERMES_HOME="$CRON_TEST_ROOT")
        self.assertEqual(self.jobs_read_with(environment), ["expanded"])

    def test_hermes_dir_is_not_a_hermes_variable(self):
        """Hermes has no HERMES_DIR variable: one set for something else must not move the check away."""
        stray = self.home / "stray"
        (stray / "cron").mkdir(parents=True)
        (stray / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job(id="stray")]}), encoding="utf-8")
        environment = dict(self.default_home(), HERMES_DIR=str(stray))
        self.assertEqual(self.jobs_read_with(environment), ["default-home"])

    def test_invalid_utf8_jobs_file_is_exit_two_not_traceback(self):
        (self.home / "cron" / "jobs.json").write_bytes(b'{"jobs": ["\xff\xfe"]}')
        result, data = self.payload([], write=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot read", data["error"])

    def test_unknown_job_is_exit_three(self):
        self.assertEqual(self.run_doctor([job()], "--job", "nope").returncode, 3)

    def test_invalid_arguments_are_exit_three(self):
        self.assertEqual(self.run_doctor([job()], "--runs", "0").returncode, 3)

    def test_empty_job_or_profile_is_exit_three_not_a_general_check(self):
        """A script that passes an empty variable must not get the verdict on all jobs instead."""
        for option in ("--job", "--profile"):
            for value in ("", "  "):
                result = self.run_doctor([job()], option, value, "--json")
                self.assertEqual(result.returncode, 3, (option, value, result.stdout))
                self.assertIn("must not be empty", json.loads(result.stdout)["error"])

    def test_wal_database_without_shared_memory_is_still_readable(self):
        """Hermes keeps executions.db in WAL mode; once the last writer exits, -wal and -shm are
        gone. The doctor must still read the history instead of reporting it as unreadable."""
        self.executions_db(rows=[("e1", "daily", "failed", datetime_iso(-60), None, None,
                                  "boom", "failed")])
        database = self.home / "cron" / "executions.db"
        connection = sqlite3.connect(database)
        connection.execute("pragma journal_mode=wal")
        connection.execute("pragma wal_checkpoint(truncate)")
        connection.close()
        for suffix in ("-wal", "-shm"):
            leftover = database.with_name(database.name + suffix)
            if leftover.exists():
                leftover.unlink()
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, result.stdout)
        unreadable = [finding for finding in data["findings"] if "unable to open" in finding]
        self.assertEqual(unreadable, [], data["findings"])

    @contextlib.contextmanager
    def no_write_access(self, directory):
        """No right to create files in directory, as for a doctor run by another user or on a read-only mount."""
        if os.name == "nt":
            user = getpass.getuser()
            subprocess.run(["icacls", str(directory), "/deny", f"{user}:(WD,AD)"], check=True, capture_output=True)
            try:
                yield
            finally:
                subprocess.run(["icacls", str(directory), "/remove:d", user], check=True, capture_output=True)
        else:
            os.chmod(directory, 0o555)
            try:
                yield
            finally:
                os.chmod(directory, 0o755)

    def wal_history(self, crashed_writer=False):
        """A WAL-mode executions.db with an undelivered run and an open incident, the writer gone. With
        crashed_writer, a newer incident was committed to -wal and never checkpointed, and -shm is lost."""
        self.executions_db(
            rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, None, "failed")],
            incidents=[("inc1", "daily", "sig", "alerted", "provider 500", "x", "y")])
        database = self.home / "cron" / "executions.db"
        connection = sqlite3.connect(database)
        connection.execute("pragma journal_mode=wal")
        connection.close()
        if crashed_writer:
            writer = ("import os, sqlite3, sys\n"
                      "connection = sqlite3.connect(sys.argv[1])\n"
                      "connection.execute('pragma wal_autocheckpoint=0')\n"
                      "connection.execute(\"insert into cron_incidents values ('inc2', 'daily', 'sig2', 'alerted', "
                      "'new', 'x', 'y')\")\n"
                      "connection.commit()\n"
                      "os._exit(0)\n")
            subprocess.run([sys.executable, "-I", "-c", writer, str(database)], check=True)
            database.with_name(database.name + "-shm").unlink()
        self.write_jobs([job()])
        now = time.time()
        self.stamp("ticker_heartbeat", f"{now} {os.getpid()}")
        self.stamp("ticker_last_success", str(now))
        return database.parent

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root ignores directory permissions")
    def test_history_is_read_without_write_access_to_the_store(self):
        """Without write access to cron/, SQLite cannot create -shm for a WAL database: mode=ro fails, on
        Linux only at the first read. The doctor must still report delivery failures and incidents, and
        must not create or change files next to the database."""
        store = self.wal_history()
        before = sorted(path.name for path in store.iterdir())
        with self.no_write_access(store):
            result, data = self.payload([job()], write=False, heartbeat=False)
        findings = " ".join(data["findings"])
        self.assertNotIn("cannot read", findings)
        self.assertIn("delivery_outcome=failed", findings)
        self.assertIn("hermes cron incidents ack inc1", findings)
        self.assertEqual(sorted(path.name for path in store.iterdir()), before)
        # Read without locks, a write by Hermes during the check is not seen consistently: say so.
        self.assertIn("read without locks", " ".join(data["notes"]))

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root ignores directory permissions")
    def test_history_read_without_its_wal_says_it_may_lag(self):
        """Read without write access and without -shm, the rows still in -wal are not seen. The doctor
        must say that the latest runs may be missing rather than present stale history as complete."""
        store = self.wal_history(crashed_writer=True)
        with self.no_write_access(store):
            result, data = self.payload([job()], write=False, heartbeat=False)
        self.assertIn("hermes cron incidents ack inc1", " ".join(data["findings"]))
        notes = " ".join(data["notes"])
        self.assertIn("read without locks", notes)
        self.assertIn("-wal (", notes)

    @unittest.skipIf(getattr(os, "geteuid", lambda: 1)() == 0, "root ignores directory permissions")
    def test_leftover_wal_is_found_next_to_a_symlinked_store(self):
        """executions.db may be a symlink (a profile or a store moved to another disk). SQLite opens the
        target, so the leftover -wal that is not read lies next to the target, not next to the link."""
        store = self.wal_history(crashed_writer=True)
        target = self.home / "elsewhere"
        target.mkdir()
        for name in ("executions.db", "executions.db-wal"):
            (store / name).rename(target / name)
        try:
            os.symlink(target / "executions.db", store / "executions.db")
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create a symlink here: {exc}")
        with self.no_write_access(target):
            result, data = self.payload([job()], write=False, heartbeat=False)
        self.assertIn("hermes cron incidents ack inc1", " ".join(data["findings"]))
        self.assertIn("-wal (", " ".join(data["notes"]))

    def test_busy_store_is_not_read_without_locks(self):
        """While a writer holds the database locked, mode=ro fails with "database is locked". That is not
        a missing -shm: reading without locks then may mix two states of a file being written. The doctor
        must report that it cannot read the history, as before the immutable fallback existed."""
        doctor = load_doctor()
        store = self.wal_history()
        writer = sqlite3.connect(store / "executions.db", isolation_level=None)
        try:
            writer.execute("pragma locking_mode=exclusive")
            writer.execute("begin exclusive")
            writer.execute("insert into cron_incidents values ('inc2', 'daily', 'sig2', 'alerted', 'new', 'x', 'y')")
            connection, error, note = doctor.connect(self.home)
            if connection is not None:
                connection.close()
            self.assertIsNone(connection, note)
            self.assertIn("database is locked", error)
        finally:
            writer.execute("rollback")
            writer.close()

    def test_invalid_arguments_with_json_print_json(self):
        result = self.run_doctor([job()], "--json", "--runs", "0")
        self.assertEqual(result.returncode, 3)
        self.assertFalse(json.loads(result.stdout)["ok"])

    def test_no_builtin_pass_changes_nothing_on_disk(self):
        self.executions_db(rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, "", "delivered")])
        self.write_jobs([job()])
        files = sorted((self.home / "cron").iterdir())
        before = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
        for arguments in ((), ("--job", "daily")):
            result, data = self.payload([], *arguments, heartbeat=False, write=False)
            self.assertIn("Daily summary", result.stdout)  # both did read the store
            self.assertEqual(data.get("history_problems", []), [])
        after = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted((self.home / "cron").iterdir())}
        self.assertEqual(before, after)

    def test_summary_counts_jobs_by_state(self):
        jobs = [job(id="a"), job(id="b"), job(id="c", enabled=False, state="paused"),
                job(id="d", enabled=False), job(id="e", enabled=False, state="completed")]
        result, data = self.payload(jobs)
        self.assertEqual(data["summary"]["total"], 5)
        self.assertEqual(data["summary"]["enabled"], 2)
        self.assertEqual(data["summary"]["paused"], 1)
        self.assertEqual(data["summary"]["disabled"], 1)
        self.assertEqual(data["summary"]["completed"], 1)
        human = self.run_doctor(jobs)
        self.assertIn("5 total · 2 enabled · 1 paused · 1 disabled · 1 completed", human.stdout)

    @unittest.skipUnless(os.name == "posix", "needs a POSIX shell pipe")
    def test_closed_pipe_is_quiet(self):
        self.write_jobs([job(id=str(n)) for n in range(300)])
        self.stamp("ticker_heartbeat", f"{time.time()} 1")
        env = os.environ | {"HERMES_HOME": str(self.home)}
        result = subprocess.run(f'"{sys.executable}" "{SCRIPT}" --no-builtin --json | head -c 10 >/dev/null',
                                shell=True, env=env, capture_output=True, text=True)
        self.assertNotIn("Traceback", result.stderr)

    # --- ticker stamps --------------------------------------------------------------------------

    def test_heartbeat_with_pid_is_fresh(self):
        # Hermes 0.21.5 writes `<epoch> <pid>`; the old parser read it as "no stamp".
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(data["scheduler"]["heartbeat_pid"], os.getpid())
        self.assertLess(data["scheduler"]["heartbeat_age_seconds"], 60)

    def test_heartbeat_without_pid_still_accepted(self):
        result, data = self.payload([job()], heartbeat=str(time.time()))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(data["scheduler"]["heartbeat_pid"])

    def test_missing_heartbeat_is_finding(self):
        result, data = self.payload([job()], heartbeat=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no ticker_heartbeat", " ".join(data["findings"]))

    def test_corrupt_heartbeat_values_are_findings(self):
        for value in ("nan 1", "inf 1", "-inf 1", "0", "garbage"):
            result, data = self.payload([job()], heartbeat=value)
            self.assertEqual(result.returncode, 1, value)
            self.assertIn("ticker_heartbeat", " ".join(data["findings"]), value)

    def test_future_heartbeat_is_not_fresh(self):
        result, data = self.payload([job()], heartbeat=f"{time.time() + 86400} 1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("in the future", " ".join(data["findings"]))

    def test_stale_heartbeat_and_stale_successful_tick_are_findings(self):
        """The main thing the doctor is for: the ticker stopped, or it loops but no tick succeeds."""
        for heartbeat_ago, success_ago, expected in ((600, 30, "stale heartbeat"), (5, 3600, "stale successful tick")):
            self.write_jobs([job()])
            self.stamp("ticker_heartbeat", f"{time.time() - heartbeat_ago} 1")
            self.stamp("ticker_last_success", str(time.time() - success_ago))
            result, data = self.payload([], write=False, heartbeat=False)
            self.assertEqual(result.returncode, 1, expected)
            self.assertEqual(len(data["findings"]), 1, data["findings"])
            self.assertIn(expected, data["findings"][0])

    # --- job records ----------------------------------------------------------------------------

    def test_half_paused_record_is_finding(self):
        result, data = self.payload([job(state="paused")])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(data["jobs"][0]["state"], "half-paused")
        self.assertIn("Hermes will not run it", " ".join(data["findings"]))

    def test_paused_at_alone_is_a_pause_marker(self):
        _, data = self.payload([job(paused_at="2026-09-01T00:00:00+00:00")])
        self.assertEqual(data["jobs"][0]["state"], "half-paused")

    def test_disabled_without_pause_marker_is_not_a_finding(self):
        result, data = self.payload([job(enabled=False)])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(data["jobs"][0]["state"], "disabled")

    def test_non_object_entries_are_reported(self):
        result, data = self.payload([None, 42, "bad", job()])
        self.assertEqual(result.returncode, 1)
        findings = " ".join(data["findings"])
        for index in ("#0", "#1", "#2"):
            self.assertIn(index, findings)

    def test_wrong_field_types_do_not_crash(self):
        result, _ = self.payload([job(state=[]), job(id="k", schedule={"kind": []}), job(id="s", last_status=[])])
        self.assertIn(result.returncode, (0, 1))

    def test_null_id_is_missing_id(self):
        _, data = self.payload([job(id=None)])
        self.assertIn("missing or invalid id", " ".join(data["findings"]))

    def test_failed_statuses_checked_without_builtin(self):
        for status in ("error", "blocked_config"):
            result, data = self.payload([job(last_status=status, last_error="boom")])
            self.assertEqual(result.returncode, 1, status)
            self.assertIn(status, " ".join(data["findings"]))

    def test_delivery_failed_status_reports_delivery_error(self):
        result, data = self.payload([job(last_status="delivery_failed", last_delivery_error="chat not found")])
        self.assertEqual(result.returncode, 1)
        self.assertIn("not delivered", " ".join(data["findings"]))

    def test_delivery_failed_without_text_or_history_is_finding(self):
        """The status alone says that the result did not arrive. The built-in doctor looks at the error text
        only, so the finding must be there with it, without it and with --job."""
        silent = job(last_status="delivery_failed", last_delivery_error=None)
        launcher, _ = self.fake_hermes(0, output="Cron doctor found no issues")
        for arguments, environment in (((), None), (("--job", "daily"), None), ((), {"HERMES_BIN": str(launcher)})):
            result = self.run_doctor([silent], *arguments, environment=environment)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("result not delivered — last_status=delivery_failed", result.stdout)

    def one_shot(self, ago, **overrides):
        """What Hermes keeps of a one-shot after its run: completed, disabled, no next run."""
        return job(**{"id": "call", "name": "Call the bank", "enabled": False, "state": "completed",
                      "schedule": {"kind": "once", "run_at": datetime_iso(-ago)}, "next_run_at": None,
                      "last_run_at": datetime_iso(-ago), **overrides})

    def test_finished_one_shot_that_failed_or_did_not_arrive_is_finding(self):
        """"Remind me in 30 minutes" ran and broke. Nobody will run it again, so silence loses the reminder.
        The built-in doctor skips finished jobs, so its presence must not hide the finding either."""
        launcher, _ = self.fake_hermes(0, output="Cron doctor found no issues")
        for fields, expected in (
                ({"last_status": "error", "last_error": "provider down"}, "last run — error: provider down"),
                ({"last_status": "delivery_failed", "last_delivery_error": "chat not found"},
                 "result not delivered — chat not found"),
                ({"last_status": "delivery_failed"}, "last_status=delivery_failed without a recorded reason")):
            broken = self.one_shot(1200, **fields)
            for arguments, environment in (((), None), (("--job", "call"), None),
                                           ((), {"HERMES_BIN": str(launcher)})):
                result = self.run_doctor([broken], *arguments, environment=environment)
                self.assertEqual(result.returncode, 1, (fields, arguments, result.stdout))
                self.assertIn(expected, result.stdout)

    def test_finished_one_shot_undelivered_by_history_is_finding(self):
        self.executions_db(rows=[("e1", "call", "completed", datetime_iso(-1200), None, datetime_iso(-1190), None,
                                  "failed")])
        result, data = self.payload([self.one_shot(1200)])
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("delivery_outcome=failed", " ".join(data["findings"]))

    def test_old_finished_one_shot_is_reported_only_when_asked_for(self):
        old = self.one_shot(3 * 86400, last_status="error", last_error="provider down")
        self.executions_db(rows=[("e1", "call", "completed", datetime_iso(-3 * 86400), None, None, None, "failed")])
        result, data = self.payload([old])
        self.assertEqual(result.returncode, 0, data["findings"])
        result, data = self.payload([old], "--job", "call")
        self.assertEqual(result.returncode, 1, result.stdout)
        findings = " ".join(data["jobs"][0]["findings"])
        self.assertIn("provider down", findings)
        self.assertIn("delivery_outcome=failed", findings)

    def test_finished_one_shot_that_worked_or_was_cancelled_is_silent(self):
        for status in ("ok", "cancelled", "delivery_queued"):
            for arguments in ((), ("--job", "call")):
                result = self.run_doctor([self.one_shot(1200, last_status=status)], *arguments)
                self.assertEqual(result.returncode, 0, (status, result.stdout))

    def test_schedule_without_its_required_part_is_finding(self):
        """`next_run_at` may still hold a good future time after a bad edit or sync; after that run Hermes
        cannot compute another (cron/jobs.py, compute_next_run)."""
        for schedule, expected in (({"kind": "cron"}, "schedule.expr"), ({"kind": "cron", "expr": " "}, "schedule.expr"),
                                   ({"kind": "interval"}, "schedule.minutes"),
                                   ({"kind": "interval", "minutes": "30"}, "schedule.minutes"),
                                   ({"kind": "once"}, "schedule.run_at"),
                                   ({"kind": "once", "run_at": "tomorrow"}, "schedule.run_at")):
            for arguments in ((), ("--job", "daily")):
                result = self.run_doctor([job(schedule=schedule)], *arguments)
                self.assertEqual(result.returncode, 1, (schedule, result.stdout))
                self.assertIn(expected, result.stdout)

    def test_every_schedule_form_hermes_stores_is_accepted(self):
        for schedule in ({"kind": "cron", "expr": "0 9 * * MON-FRI", "display": "weekdays at 9am"},
                         {"kind": "interval", "minutes": 30, "display": "every 30m"},
                         {"kind": "once", "run_at": "2099-01-01T09:00:00+07:00", "display": "once"},
                         {"kind": "once", "run_at": "2099-01-01T09:00:00"}):  # older stores: no offset
            result, data = self.payload([job(schedule=schedule)])
            self.assertEqual(result.returncode, 0, (schedule, data["findings"]))

    def test_quota_hold_is_note_not_finding(self):
        """Hermes stores a quota hold as last_status=error plus quota_hold_until, never as "held"."""
        held = job(last_status="error", last_error="429 usage limit", quota_hold_until=datetime_iso(3600),
                   next_run_at=datetime_iso(3600))
        result, data = self.payload([held])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("held until", " ".join(data["notes"]))

    def test_expired_quota_hold_is_a_failure_again(self):
        result, data = self.payload([job(last_status="error", last_error="429", quota_hold_until=datetime_iso(-3600))])
        self.assertEqual(result.returncode, 1)
        self.assertIn("last run", " ".join(data["findings"]))

    def test_overdue_uses_fifteen_minute_grace(self):
        self.assertEqual(self.run_doctor([job(next_run_at=datetime_iso(-10 * 60))]).returncode, 0)
        result, data = self.payload([job(next_run_at=datetime_iso(-20 * 60))])
        self.assertEqual(result.returncode, 1)
        self.assertIn("overdue", " ".join(data["findings"]))

    def test_jitter_window_is_not_overdue(self):
        """`jitter_seconds` (1.0.8) starts a cron slot late on purpose: 20 minutes past it is on time for a job
        that may start up to an hour late, and 80 minutes is not. Intervals and one-shots are never spread."""
        for ago, fields, code in ((20, {"jitter_seconds": 3600}, 0), (80, {"jitter_seconds": 3600}, 1),
                                  (20, {"jitter_seconds": 60}, 1), (20, {"jitter_seconds": "3600"}, 1),
                                  (20, {"jitter_seconds": 3600, "schedule": {"kind": "interval", "minutes": 30}}, 1)):
            result, data = self.payload([job(next_run_at=datetime_iso(-ago * 60), **fields)])
            self.assertEqual(result.returncode, code, (ago, fields, data["findings"]))
            self.assertEqual("overdue" in " ".join(data["findings"]), bool(code), (ago, fields))

    def test_naive_next_run_is_note_not_guess(self):
        result, data = self.payload([job(next_run_at="2000-01-01T09:00:00")])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("no timezone", " ".join(data["notes"]))

    def test_failure_streak_is_finding(self):
        result, data = self.payload([job(failure_streak=3)])
        self.assertEqual(result.returncode, 1)
        self.assertIn("3 failed runs", " ".join(data["findings"]))

    def test_thread_note_only_for_chats_with_threads(self):
        direct = job(id="dm", deliver="telegram:42")
        threaded = job(id="topic", deliver="telegram:-1001:7")
        lobby = job(id="lobby", deliver="telegram:-1001")
        _, data = self.payload([direct, threaded, lobby])
        notes = " ".join(data["notes"])
        self.assertIn("lobby", notes)
        self.assertNotIn('dm "', notes)
        # Made in a topic, a Telegram or Slack job without a thread goes to that topic (cron/scheduler_delivery.py).
        for chat_id, thread, warned in (("-1001", "7", False), (-1001, 7, False), ("-1001", None, True), ("-1002", "7", True)):
            lobby["origin"] = {"platform": "telegram", "chat_id": chat_id, "thread_id": thread}
            _, data = self.payload([direct, threaded, lobby])
            self.assertEqual("general feed" in " ".join(data["notes"]), warned, lobby["origin"])

    def test_pinned_model_is_note(self):
        _, data = self.payload([job(model="model-x", provider="provider-y")])
        self.assertIn("pinned model (model-x · provider-y)", " ".join(data["notes"]))
        _, data = self.payload([job(model="model-x", no_agent=True, script="ping.py")])
        self.assertNotIn("pinned", " ".join(data["notes"]))

    # --- run history ----------------------------------------------------------------------------

    def test_open_incident_and_failed_delivery_from_history(self):
        self.executions_db(
            rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, None, "failed")],
            incidents=[("inc1", "daily", "sig", "alerted", "provider 500", "x", "y"),
                       ("inc2", "daily", "sig2", "closed", "old", "x", "y")])
        result, data = self.payload([job()])
        findings = " ".join(data["findings"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("hermes cron incidents ack inc1", findings)
        self.assertNotIn("inc2", findings)
        self.assertIn("delivery_outcome=failed", findings)

    def test_latest_completed_run_is_chosen_by_instant_not_text(self):
        # 17:30+07:00 is 10:30 UTC — older than 11:00 UTC, although it sorts later as text.
        self.executions_db(rows=[
            ("a", "daily", "completed", "2026-09-30T17:30:00+07:00", None, None, None, "failed"),
            ("b", "daily", "completed", "2026-09-30T11:00:00+00:00", None, None, None, "delivered"),
            ("c", "daily", "failed", "2026-09-30T12:00:00+00:00", None, None, "boom", None),
        ])
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, data["findings"])

    def test_equal_timestamps_pick_the_later_row(self):
        self.executions_db(rows=[
            ("a", "daily", "completed", "2026-09-30T11:00:00+00:00", None, None, None, "delivered"),
            ("b", "daily", "completed", "2026-09-30T11:00:00+00:00", None, None, None, "failed"),
        ])
        _, data = self.payload([job()])
        self.assertIn("delivery_outcome=failed", " ".join(data["findings"]))

    def test_partial_incident_schema_does_not_hide_delivery_failures(self):
        self.executions_db(
            rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, None, "failed")],
            incident_columns="id text")
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 1)
        self.assertIn("delivery_outcome=failed", " ".join(data["findings"]))
        self.assertIn("unexpected schema", " ".join(data["notes"]))

    def test_open_incident_of_a_removed_job_is_note(self):
        self.executions_db(incidents=[("inc9", "gone", "sig", "alerted", "provider 500", "x", "y")])
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, data["findings"])
        self.assertIn("open incident inc9 belongs to a removed job (gone)", " ".join(data["notes"]))

    def test_empty_history_database_is_note(self):
        """A file cut to zero bytes (a full disk) opens as a valid empty database: say that nothing was read."""
        (self.home / "cron" / "executions.db").write_bytes(b"")
        for arguments in ((), ("--job", "daily")):
            result = self.run_doctor([job()], *arguments)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("executions.db has no executions table", result.stdout)

    def test_unreadable_history_is_finding(self):
        (self.home / "cron" / "executions.db").write_bytes(b"not a database at all")
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot read", " ".join(data["findings"]))

    def test_special_characters_in_home_path(self):
        # "?" is not allowed in Windows file names; the URI escaping is still exercised by "#" and "%".
        special = self.home / ("a #b %c Кир" + ("" if os.name == "nt" else " ?d"))
        (special / "cron").mkdir(parents=True)
        self.home = special
        self.executions_db(rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, None, "failed")])
        _, data = self.payload([job()])
        self.assertIn("delivery_outcome=failed", " ".join(data["findings"]))

    # --- --job ----------------------------------------------------------------------------------

    def test_job_detail_shows_runs_delivery_and_next_run(self):
        self.executions_db(rows=[("e1", "daily", "completed", "2026-09-30T00:00:00+00:00", None, None, "", "delivered")])
        result = self.run_doctor([job()], "--job", "daily")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("delivery: delivered", result.stdout)
        self.assertIn("next run: 2099-01-01T09:00:00+00:00", result.stdout)

    def test_job_detail_reports_findings_and_exit_one(self):
        result, data = self.payload([job(state="error", last_error="bad cron")], "--job", "daily")
        self.assertEqual(result.returncode, 1)
        self.assertFalse(data["ok"])
        self.assertIn("state=error", " ".join(data["jobs"][0]["findings"]))

    def test_job_detail_surfaces_history_problems(self):
        (self.home / "cron" / "executions.db").write_bytes(b"not a database at all")
        result, data = self.payload([job()], "--job", "daily")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(data["history_problems"])

    def test_job_detail_reports_a_failed_second_read(self):
        """--job reads the history twice. When a writer takes the lock in between, the runs are missing from the
        output: that is an incomplete check, not a healthy job. The lock here is a real SQLite one."""
        self.executions_db(rows=[("e1", "daily", "completed", datetime_iso(-60), None, None, None, "delivered")])
        self.write_jobs([job()])
        doctor = load_doctor()
        first_read = doctor.history
        writer = sqlite3.connect(self.home / "cron" / "executions.db", isolation_level=None)

        def then_locked(home):
            result = first_read(home)
            writer.execute("begin exclusive")
            return result

        doctor.history = then_locked
        try:
            data, code = doctor.report(self.home, "daily", 10, False)
        finally:
            writer.execute("rollback")
            writer.close()
        self.assertEqual(code, 1, data)
        self.assertIn("database is locked", " ".join(data["jobs"][0]["findings"]))

    def test_job_detail_names_the_model_a_run_would_use(self):
        """An unpinned job takes cron.model first (cron/scheduler.py); a no_agent job runs no model at all."""
        (self.home / "scripts").mkdir()
        (self.home / "scripts" / "ok.py").write_text("print('x')\n", encoding="utf-8")
        for fields, expected in (({}, "model: cron.model, else the main model"),
                                 ({"model": "model-x"}, "model: model-x"),
                                 ({"no_agent": True, "script": "ok.py"}, "model: not used (no_agent)")):
            self.assertIn(expected, self.run_doctor([job(**fields)], "--job", "daily").stdout)

    def test_job_detail_names_the_tools_a_run_gets(self):
        """"The run says it has no terminal": the answer is in the record. Hermes 1.1.0 gives a job the agent made
        without naming toolsets a read-only list and marks it; `list` shows neither that mark nor an empty list. A named
        list also brings the enabled MCP servers, unless it has `no_mcp`; only a real `true` is the mark."""
        (self.home / "scripts").mkdir()
        (self.home / "scripts" / "ok.py").write_text("print('x')\n", encoding="utf-8")
        read_only = ["web", "search", "no_mcp"]
        for fields, expected in (
                ({}, "tools: the toolsets of the cron platform"),
                ({"enabled_toolsets": []}, "tools: none (enabled_toolsets is [])"),
                ({"enabled_toolsets": ["terminal", "web"]},
                 "tools: terminal, web (no `no_mcp`: enabled MCP servers too, unless the list names some)\n"),
                ({"enabled_toolsets": ["terminal", "no_mcp"]}, "tools: terminal, no_mcp\n"),
                ({"enabled_toolsets": ["web", "no_mcp"], "enabled_toolsets_defaulted": "yes"}, "tools: web, no_mcp\n"),
                ({"enabled_toolsets": read_only, "enabled_toolsets_defaulted": True},
                 "tools: web, search, no_mcp (read-only set chosen by Hermes: no toolsets were named)"),
                ({"no_agent": True, "script": "ok.py"}, "tools: not used (no_agent)")):
            with self.subTest(fields):
                self.assertIn(expected, self.run_doctor([job(**fields)], "--job", "daily").stdout)

    # --- built-in doctor ------------------------------------------------------------------------

    def fake_hermes(self, exit_code, output="Cron doctor found 1 issue(s) across 1 job(s):", before=""):
        record = self.home / "argv.json"
        fake = self.home / "fake-hermes.py"
        fake.write_text(
            "import json, sys\n"
            f"json.dump(sys.argv[1:], open({str(record)!r}, 'w'))\n"
            f"{before}\n"
            f"print({output!r})\n"
            f"sys.exit({exit_code})\n", encoding="utf-8")
        launcher = self.home / ("fake-hermes.cmd" if os.name == "nt" else "fake-hermes")
        if os.name == "nt":
            launcher.write_text(f'@"{sys.executable}" "{fake}" %*\n', encoding="utf-8")
        else:
            launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n', encoding="utf-8")
            launcher.chmod(0o755)
        return launcher, record

    def test_builtin_doctor_output_is_included(self):
        launcher, record = self.fake_hermes(1)
        # Without the built-in doctor ours runs the basic checks; with it, it does not duplicate them.
        result, data = self.payload([job(last_status="error")], environment={"HERMES_BIN": str(launcher)})
        self.assertTrue(data["builtin"]["ran"], data["builtin"])
        # The profile is always named: a bare call would follow `hermes profile use` to another home.
        self.assertEqual(json.loads(record.read_text(encoding="utf-8")), ["--profile", "default", "cron", "doctor"])
        self.assertEqual(result.returncode, 1)
        findings = " ".join(data["findings"])
        self.assertIn("built-in", findings)
        self.assertNotIn("last run — error", findings)

    def test_builtin_doctor_that_dies_with_code_one_is_a_failure(self):
        """Python exits with 1 on a traceback, the same code as "issues found": then nothing was checked, and
        the basic checks must run here."""
        launcher, _ = self.fake_hermes(1, before="raise ImportError('No module named croniter')")
        result, data = self.payload([job(last_status="error", last_error="boom")],
                                    environment={"HERMES_BIN": str(launcher)})
        self.assertEqual(result.returncode, 1)
        self.assertFalse(data["builtin"]["ran"])
        findings = " ".join(data["findings"])
        self.assertIn("built-in `hermes cron doctor` failed", findings)
        self.assertIn("last run — error: boom", findings)

    def test_builtin_doctor_that_hangs_or_does_not_start_is_a_failure(self):
        launcher, _ = self.fake_hermes(0, before="import time; time.sleep(4)")
        self.write_jobs([job(last_status="error", last_error="boom")])
        for binary, expected in ((launcher, "no answer in 1 s"), (self.home / "no-such-hermes", "could not start")):
            doctor = load_doctor()
            doctor.BUILTIN_TIMEOUT = 1
            doctor.hermes_binary = lambda: str(binary)
            data, code = doctor.report(self.home, None, 10, True)
            self.assertEqual(code, 1)
            findings = " ".join(data["findings"])
            self.assertIn(f"failed ({expected}", findings)
            self.assertIn("last run — error: boom", findings)

    def test_builtin_doctor_does_not_wait_on_the_callers_stdin(self):
        """Started from a process that keeps its stdin pipe open, the child must not inherit that pipe."""
        launcher, _ = self.fake_hermes(0, output="Cron doctor found no issues", before="sys.stdin.read()")
        self.write_jobs([job()])
        environment = dict(os.environ, HERMES_HOME=str(self.home), HERMES_BIN=str(launcher))
        doctor = subprocess.Popen([sys.executable, str(SCRIPT), "--json"], env=environment, stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            doctor.wait(timeout=30)
        finally:
            doctor.stdin.close()  # lets a waiting child finish
            doctor.wait(timeout=30)

    # --- named profiles and the tick error marker ------------------------------------------------

    def profile_home(self, name="work"):
        home = self.home / "profiles" / name
        (home / "cron").mkdir(parents=True)
        (home / "config.yaml").write_text("", encoding="utf-8")  # one of the files that make it a profile for Hermes
        (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job(id=f"{name}-job", name=f"{name} job")]}),
                                                 encoding="utf-8")
        now = time.time()
        (home / "cron" / "ticker_heartbeat").write_text(f"{now} {os.getpid()}", encoding="utf-8")
        (home / "cron" / "ticker_last_success").write_text(str(now), encoding="utf-8")
        return home

    def test_what_is_left_of_a_deleted_profile_is_no_profile(self):
        """A late heartbeat brings back the folder of a deleted profile. Hermes refuses every command while such a
        profile is the active one (hermes_constants.py, named_profile_is_live): "all fine" would be false."""
        home = self.profile_home()
        (self.home / "active_profile").write_text("work", encoding="utf-8")
        self.assertEqual(self.payload([job()])[0].returncode, 0)
        tombstone = self.home / "profiles" / ".deleted" / "work"
        tombstone.parent.mkdir()
        tombstone.write_bytes(b"deleted\n")
        self.assertEqual(self.payload([job()])[0].returncode, 2)
        tombstone.unlink()
        (home / "config.yaml").unlink()
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 2, data)
        self.assertIn("hermes profile use default", data["error"])
        self.assertEqual(self.run_doctor([job()], "--profile", "work").returncode, 3)

    def test_profile_reads_its_own_store(self):
        self.profile_home()
        result, data = self.payload([job()], "--profile", "Work")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual([item["id"] for item in data["jobs"]], ["work-job"])

    def test_default_profile_is_the_root_home(self):
        _, data = self.payload([job()], "--profile", "default")
        self.assertEqual([item["id"] for item in data["jobs"]], ["daily"])

    def test_unknown_or_invalid_profile_is_exit_three(self):
        self.assertEqual(self.run_doctor([job()], "--profile", "missing").returncode, 3)
        self.assertEqual(self.run_doctor([job()], "--profile", "../x").returncode, 3)

    def test_profile_is_passed_to_builtin_doctor(self):
        self.profile_home()
        launcher, record = self.fake_hermes(0)
        self.payload([job()], "--profile", "work", environment={"HERMES_BIN": str(launcher)})
        self.assertEqual(json.loads(record.read_text(encoding="utf-8")), ["--profile", "work", "cron", "doctor"])

    def test_profile_resolves_from_root_when_home_is_a_profile(self):
        """HERMES_HOME may already point at a profile: --profile still means a sibling or the root."""
        work = self.profile_home("work")
        self.profile_home("other")
        env = {"HERMES_HOME": str(work)}
        _, data = self.payload([job()], "--profile", "other", environment=env)
        self.assertEqual([item["id"] for item in data["jobs"]], ["other-job"])
        _, data = self.payload([job()], "--profile", "default", environment=env)
        self.assertEqual([item["id"] for item in data["jobs"]], ["daily"])

    def stamps(self, success_ago, error_ago=None, error_text="sqlite3.OperationalError: database is locked"):
        """Fixed stamps with a guaranteed order; the doctor runs with heartbeat=False so none is rewritten."""
        now = time.time()
        self.write_jobs([job()])
        self.stamp("ticker_heartbeat", f"{now} {os.getpid()}")
        self.stamp("ticker_last_success", str(now - success_ago))
        if error_ago is not None:
            self.stamp("ticker_last_error", f"{now - error_ago}\n{error_text}\n")

    def test_failed_last_tick_is_finding(self):
        self.stamps(success_ago=120, error_ago=60)
        result, data = self.payload([job()], write=False, heartbeat=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertRegex(" ".join(data["findings"]), r"the last tick failed \((\d+ s|\d min) ago\)")
        self.assertIn("database is locked", data["scheduler"]["last_tick_error"])

    def test_tick_error_older_than_last_success_is_ignored(self):
        self.stamps(success_ago=60, error_ago=600, error_text="old failure")
        result, data = self.payload([job()], write=False, heartbeat=False)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_unreadable_or_empty_tick_error_is_finding(self):
        self.stamps(success_ago=60)
        (self.home / "cron" / "ticker_last_error").mkdir()  # cannot be read as a file
        result, data = self.payload([job()], write=False, heartbeat=False)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("cannot read ticker_last_error", " ".join(data["findings"]))
        (self.home / "cron" / "ticker_last_error").rmdir()
        self.stamp("ticker_last_error", f"{time.time()}\n")
        _, data = self.payload([job()], write=False, heartbeat=False)
        self.assertIn("holds no message", " ".join(data["findings"]))

    # --- checks the built-in doctor makes, repeated for --job and without it ---------------------

    def test_crashed_builtin_doctor_is_finding(self):
        launcher, _ = self.fake_hermes(2)
        result, data = self.payload([job()], environment={"HERMES_BIN": str(launcher)})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertFalse(data["builtin"]["ran"])
        self.assertIn("built-in `hermes cron doctor` failed (exit code 2", " ".join(data["findings"]))

    def test_active_one_shot_without_next_run_is_finding(self):
        once = job(schedule={"kind": "once", "run_at": "2099-01-01T09:00:00+00:00"}, next_run_at=None)
        _, data = self.payload([once])
        self.assertIn("active job has no next_run_at", " ".join(data["findings"]))

    def test_job_detail_checks_script_workdir_and_fire_error(self):
        (self.home / "scripts").mkdir()
        (self.home / "scripts" / "ok.py").write_text("print('x')\n", encoding="utf-8")
        broken = job(script="missing.py", workdir=str(self.home / "no-such-dir"),
                     last_fire_error={"at": "2026-10-14T03:00:00+00:00", "detail": "worker exited before ack"})
        result = self.run_doctor([broken], "--job", "daily")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("script not found", result.stdout)
        self.assertIn("workdir not found", result.stdout)
        self.assertIn("last fire did not dispatch — worker exited before ack", result.stdout)
        result = self.run_doctor([job(script="ok.py")], "--job", "daily")
        self.assertNotIn("script", " ".join(line for line in result.stdout.splitlines() if "🔴" in line))

    def test_workdir_of_an_unknown_user_is_finding_not_traceback(self):
        """A job moved from another machine: `~name` cannot be expanded here. One such job must not take the
        report on all the others with it. (Windows guesses other users' homes only when USERNAME matches.)"""
        moved = job(workdir="~no-such-user-here/project")
        for arguments in ((), ("--job", "daily")):
            result = self.run_doctor([moved, job(id="b", state="error", last_error="bad cron")], *arguments,
                                     environment={"USERNAME": "somebody-else"})
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("workdir cannot be resolved: ~no-such-user-here/project", result.stdout)

    def test_workdir_must_be_a_directory(self):
        folder = self.home / "мой проект"
        folder.mkdir()
        (folder / "notes.txt").write_text("x", encoding="utf-8")
        result, data = self.payload([job(workdir=str(folder))])
        self.assertEqual(result.returncode, 0, data["findings"])
        _, data = self.payload([job(workdir=str(folder / "notes.txt"))])
        self.assertIn("workdir is not a directory", " ".join(data["findings"]))

    def test_script_outside_scripts_dir_is_finding(self):
        (self.home / "scripts").mkdir()
        _, data = self.payload([job(script="../outside.py")])
        self.assertIn("script resolves outside", " ".join(data["findings"]))

    def test_unopenable_executions_db_is_finding(self):
        (self.home / "cron" / "executions.db").mkdir()  # exists, but is not a database
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("executions", " ".join(data["findings"]))

    def test_missing_executions_db_is_only_a_note(self):
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("executions.db not found", " ".join(data["notes"]))

    def test_read_only_tick_lock_makes_store_unwritable(self):
        doctor = load_doctor()
        lock = self.home / "cron" / ".tick.lock"
        lock.write_text("", encoding="utf-8")
        lock.chmod(0o444)
        try:
            if os.access(lock, os.W_OK):
                self.skipTest("running as a user that ignores file modes")
            self.assertIn("not writable", " ".join(doctor.store_health(self.home)))
        finally:
            lock.chmod(0o644)

    def test_null_name_prints_as_question_mark(self):
        self.executions_db(incidents=[("i1", "daily", "sig", "alerted", "boom", datetime_iso(-60), datetime_iso(-60))])
        _, data = self.payload([job(name=None)])
        findings = " ".join(data["findings"])
        self.assertIn('daily "?"', findings)
        self.assertNotIn('"None"', findings)

    def test_missing_cli_falls_back_to_basic_checks(self):
        missing = str(self.home / "no-such-hermes")
        result, data = self.payload([job(last_status="error")], environment={"HERMES_BIN": missing})
        self.assertFalse(data["builtin"]["ran"])
        self.assertIn("last run — error", " ".join(data["findings"]))

    DISPATCH = ("Restart-safe cron worker dispatch failed: cron external worker exited before "
                "ownership acknowledgement (exit 1) [execution {}]")

    def failed_runs(self, specs):
        """(job_id, seconds ago, error) → failed execution rows; the error may hold a per-run id."""
        rows = []
        for index, (job_id, ago, error) in enumerate(specs):
            moment = datetime_iso(-ago)
            rows.append((f"r{index}", job_id, "failed", moment, moment, moment,
                         error.format(f"{index:04d}abcdef{index:04d}"), None))
        return rows

    def test_same_error_in_three_jobs_is_one_finding(self):
        """The 0.21.3 outage shape: one dispatch error across jobs, all other fields look healthy."""
        self.executions_db(rows=self.failed_runs(
            [(name, ago, self.DISPATCH) for name in ("daily", "tick", "backup") for ago in (300, 1800)]))
        result, data = self.payload([job(), job(id="tick", name="Tick"), job(id="backup", name="Backup")])
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(data["shared_failures"]), 1)
        group = data["shared_failures"][0]
        self.assertEqual((group["jobs"], group["runs"]), (["backup", "daily", "tick"], 6))
        findings = " ".join(data["findings"])
        self.assertIn("the same error failed 3 jobs", findings)
        self.assertIn("ownership acknowledgement", findings)

    def test_shared_error_names_the_host_only_when_the_error_does(self):
        """Three jobs with one expired key are not a broken scheduler: sending the reader to the host is wrong.
        A dispatch failure or a full disk is, whatever the jobs do."""
        jobs = [job(), job(id="tick", name="Tick"), job(id="backup", name="Backup")]
        for error, host in (("HTTP 401: invalid API key", False), ("report.json: unexpected field", False),
                            (self.DISPATCH, True), ("OSError: [Errno 28] No space left on device", True)):
            self.executions_db(rows=self.failed_runs([(name, 300, error) for name in ("daily", "tick", "backup")]))
            result, data = self.payload(jobs)
            finding = " ".join(data["findings"])
            self.assertEqual(result.returncode, 1, error)
            self.assertIn("the same error failed 3 jobs", finding)
            self.assertEqual("the scheduler or its host is broken" in finding, host, error)
            self.assertEqual("a common cause is possible" in finding, not host, error)
            (self.home / "cron" / "executions.db").unlink()

    def test_two_jobs_old_runs_and_different_errors_are_not_shared(self):
        self.executions_db(rows=self.failed_runs([
            ("daily", 300, self.DISPATCH), ("tick", 300, self.DISPATCH),          # only two jobs
            ("a", 2 * 86400, "disk full"), ("b", 2 * 86400, "disk full"), ("c", 2 * 86400, "disk full"),
            ("x", 600, "provider 500"), ("y", 600, "timeout"), ("z", 600, "bad key"),
        ]))
        result, data = self.payload([job()])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(data["shared_failures"], [])

    def test_restart_interruptions_are_not_a_fault(self):
        self.executions_db(rows=self.failed_runs(
            [(name, 120, "Interrupted by shutdown before terminal completion.")
             for name in ("daily", "tick", "backup")]))
        self.assertEqual(self.payload([job()])[1]["shared_failures"], [])

    def test_gateway_shutdown_texts_are_not_a_fault(self):
        """The exact texts Hermes 0.22.2 writes when a gateway restart interrupts running jobs."""
        for text in ("Interrupted by gateway shutdown before terminal completion.",
                     "Interrupted by gateway shutdown before the run finished (tool subprocess was killed mid-flight).",
                     "Gateway shutdown (drain) killed the job's tool subprocess before the run finished."):
            self.executions_db(rows=self.failed_runs([(name, 120, text) for name in ("daily", "tick", "backup")]))
            self.assertEqual(self.payload([job()])[1]["shared_failures"], [], text)
            (self.home / "cron" / "executions.db").unlink()

    def test_executions_without_error_column_is_a_note(self):
        connection = sqlite3.connect(self.home / "cron" / "executions.db")
        connection.execute("create table executions (id text, job_id text, status text, claimed_at text)")
        connection.commit()
        connection.close()
        result, data = self.payload([job()])
        self.assertIn("shared failures not checked", " ".join(data["notes"]))

    def test_measured_durations_do_not_split_one_fault(self):
        """Hermes 0.21.6 masks durations in incident signatures; the doctor groups the same way."""
        self.executions_db(rows=self.failed_runs([
            ("daily", 300, "worker idle for 603s, killed"), ("tick", 300, "worker idle for 612s, killed"),
            ("backup", 300, "worker idle for 1.5 minutes, killed")]))
        result, data = self.payload([job(), job(id="tick", name="Tick"), job(id="backup", name="Backup")])
        self.assertEqual(len(data["shared_failures"]), 1, result.stdout)

    # --- Hermes 0.21.6: sticky last_failure, cron store health ---------------------------------

    def test_recovered_last_failure_is_note(self):
        failure = {"at": "2026-10-07T03:00:00+00:00", "detail": "provider timeout"}
        result, data = self.payload([job(last_failure=failure)])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("last failure at 2026-10-07T03:00:00+00:00: provider timeout — recovered since",
                      " ".join(data["notes"]))
        self.assertEqual(data["jobs"][0]["last_failure"], failure)

    def test_last_failure_of_failing_job_is_not_repeated(self):
        failure = {"at": "2026-10-07T03:00:00+00:00", "detail": "provider timeout"}
        _, data = self.payload([job(last_status="error", last_error="provider timeout", last_failure=failure)])
        self.assertNotIn("recovered since", " ".join(data["notes"]))

    def test_job_detail_shows_last_failure(self):
        failure = {"at": "2026-10-07T03:00:00+00:00", "detail": "provider timeout"}
        result = self.run_doctor([job(last_failure=failure)], "--job", "daily")
        self.assertIn("last failure: 2026-10-07T03:00:00+00:00 — provider timeout", result.stdout)

    def test_store_findings(self):
        doctor = load_doctor()
        store = self.home / "cron"
        self.assertEqual(doctor.store_findings(store, True, 10 << 30), [])
        self.assertIn("not writable", doctor.store_findings(store, False, 10 << 30)[0])
        self.assertIn("only 50 MB free", doctor.store_findings(store, True, 50 << 20)[0])
        self.assertEqual(doctor.store_findings(store, True, None), [])
        self.assertEqual(doctor.store_health(self.home), [])  # a writable temp dir with free space

    # --- Hermes 0.22.4: auto-pause, headless tick, settled deliveries, command-line scripts ------

    # Exact engine texts (v0.22.4 cron/scheduler_authority.py, scheduler_gateway_gate.py,
    # scheduler_delivery.py); the job name and receipt are made up.
    AUTO_PAUSES = (
        "cron admission identity conflict",
        "Cron execution unverified; reconcile /home/u/.hermes/cron/admissions/ab12.json: "
        "unknown_execution: cron admission was not replayed",
        "unknown_execution: cron admission was not replayed",
        "Canonical cron unknown; no automatic re-execution",
    )
    SKIP_ABSENT = ("Skipped: the gateway is not running, so agent jobs cannot fire; they run at the next tick "
                   "once it is up. Start it with `hermes gateway start` (or `hermes gateway install` for a "
                   "service).")
    SKIP_STARTING = ("Skipped: the gateway is starting (control_socket_timeout), so agent jobs cannot fire; they "
                     "run at the next tick once it is ready. Check it with `hermes gateway status`.")
    PARKED = ("bot-chat:work queued (receipt 3f2a9c1d7e44): target profile not running; admitted once it is")
    # v1.0.8 cron/bot_chat_legacy.py, park(): other reasons, another ending.
    PARKED_TEXTS = (
        PARKED,
        "bot-chat:work queued (receipt 3f2a9c1d7e44): target profile not running; admitted once it clears",
        "bot-chat:work queued (receipt 3f2a9c1d7e44): target owner busy (draining); admitted once it clears",
        "bot-chat:work queued (receipt 3f2a9c1d7e44): target authority unreachable before the send; "
        "admitted once it clears",
    )

    def auto_paused(self, reason, **overrides):
        return job(enabled=False, state="paused", paused_at="2026-10-22T03:00:00+07:00",
                   paused_reason=reason, **overrides)

    def test_hermes_auto_pause_is_finding(self):
        for reason in self.AUTO_PAUSES:
            result, data = self.payload([self.auto_paused(reason)])
            findings = " ".join(data["findings"])
            self.assertEqual(result.returncode, 1, reason)
            self.assertIn("Hermes paused this job after a fire it could not verify", findings, reason)
            self.assertIn("hermes cron runs daily", findings, reason)

    def test_auto_paused_past_one_shot_mentions_resume_at(self):
        once = self.auto_paused(self.AUTO_PAUSES[3], schedule={"kind": "once", "run_at": datetime_iso(-7200)},
                                next_run_at=None)
        _, data = self.payload([once])
        self.assertIn("hermes cron resume daily --at", " ".join(data["findings"]))
        _, data = self.payload([self.auto_paused(self.AUTO_PAUSES[3])])  # recurring: no one-shot advice
        self.assertNotIn("--at <ISO>", " ".join(data["findings"]))

    def test_operator_pause_stays_silent(self):
        """Regression guard: a pause a person set, with any reason or none, is not a finding."""
        for reason in ("holiday", "", None, 123, ["unknown_execution: x"], "paused after unknown_execution: x"):
            result, data = self.payload([self.auto_paused(reason)])
            self.assertEqual(result.returncode, 0, (reason, data["findings"]))

    def skipped(self, job_id, detail, **overrides):
        fields = {"next_run_at": datetime_iso(-3600), **overrides}
        return job(id=job_id, name=job_id.title(), last_fire_error={"at": datetime_iso(-60), "detail": detail},
                   **fields)

    def test_gateway_skip_in_two_jobs_is_one_finding(self):
        jobs = [self.skipped("a", self.SKIP_ABSENT), self.skipped("b", self.SKIP_STARTING),
                job(id="watch", name="Watch", no_agent=True, script="w.sh")]
        (self.home / "scripts").mkdir()
        (self.home / "scripts" / "w.sh").write_text("true\n", encoding="utf-8")
        result, data = self.payload(jobs)
        findings = data["findings"]
        joined = " ".join(findings)
        self.assertEqual(result.returncode, 1)
        grouped = [item for item in findings if "agent jobs were skipped because the gateway was not ready" in item]
        self.assertEqual(len(grouped), 1, findings)
        self.assertIn("2 agent jobs", grouped[0])
        self.assertIn("not running", grouped[0])
        self.assertIn("starting (control_socket_timeout)", grouped[0])
        self.assertNotIn("last fire did not dispatch", joined)
        self.assertNotIn("overdue", joined)
        self.assertEqual(data["skipped_fires"]["jobs"], ["a", "b"])
        # With the built-in doctor ours adds the same single finding.
        launcher, _ = self.fake_hermes(1)
        _, data = self.payload(jobs, environment={"HERMES_BIN": str(launcher)})
        self.assertEqual(data["skipped_fires"]["jobs"], ["a", "b"])
        self.assertEqual(sum("agent jobs were skipped" in item for item in data["findings"]), 1)
        # --job shows the group instead of a lone overdue job.
        result, data = self.payload(jobs, "--job", "a")
        detail = " ".join(data["jobs"][0]["findings"])
        self.assertIn("agent jobs were skipped because the gateway was not ready", detail)
        self.assertNotIn("overdue", detail)

    def test_single_or_unrelated_fire_errors_are_not_grouped(self):
        """Regression guard: one skipped job keeps its own finding; other fire errors never group."""
        lone = self.skipped("a", self.SKIP_ABSENT, next_run_at="2099-01-01T09:00:00+00:00")
        result, data = self.payload([lone])
        self.assertIn("last fire did not dispatch — Skipped: the gateway is not running", " ".join(data["findings"]))
        self.assertIsNone(data.get("skipped_fires"))
        other = [self.skipped(name, "worker exited before ack", next_run_at="2099-01-01T09:00:00+00:00")
                 for name in ("a", "b", "c")]
        _, data = self.payload(other)
        self.assertIsNone(data.get("skipped_fires"))
        self.assertEqual(sum("last fire did not dispatch" in item for item in data["findings"]), 3)
        duplicate = [lone, dict(lone)]  # one id twice is one job, not two
        _, data = self.payload(duplicate)
        self.assertIsNone(data.get("skipped_fires"))
        for broken in ("Skipped: the gateway is not running", ["x"], {"detail": 5}, {"detail": None}):
            result, data = self.payload([job(last_fire_error=broken), job(id="b", last_fire_error=broken)])
            self.assertNotIn("Traceback", result.stderr)
            self.assertIsNone(data.get("skipped_fires"))

    def queued_run(self, job_id="daily", status="completed", claimed=-7200, finished=-7000, outcome="queued"):
        claimed_at = claimed if isinstance(claimed, (str, type(None))) else datetime_iso(claimed)
        finished_at = finished if isinstance(finished, (str, type(None))) else datetime_iso(finished)
        return ("q-" + status, job_id, status, claimed_at, claimed_at, finished_at, None, outcome)

    def test_stale_queued_delivery_is_note(self):
        for status in ("completed", "failed", "unknown"):
            self.executions_db(rows=[self.queued_run(status=status)])
            result, data = self.payload([job()])
            self.assertEqual(result.returncode, 0, (status, data["findings"]))
            self.assertIn("still queued", " ".join(data["notes"]), status)
            result = self.run_doctor([job()], "--job", "daily")
            self.assertIn("still queued", result.stdout, status)
            (self.home / "cron" / "executions.db").unlink()

    def test_fresh_or_unjudgeable_queued_delivery_is_silent(self):
        """Regression guard: a fresh, long-running, naive, future or broken stamp is never judged stale."""
        for claimed, finished in ((-120, -60), (-7200, -60), ("2026-01-01T00:00:00", None),
                                  (3600 * 5, None), ("garbage", "garbage"), (None, None)):
            self.executions_db(rows=[self.queued_run(claimed=claimed, finished=finished)])
            result, data = self.payload([job()])
            self.assertEqual(result.returncode, 0, (claimed, finished, data["findings"]))
            self.assertNotIn("still queued", " ".join(data["notes"]), (claimed, finished))
            (self.home / "cron" / "executions.db").unlink()

    def test_command_line_script_hint(self):
        (self.home / "scripts").mkdir()
        for script in ("echo hi", "df -h\t/", "a\nb"):
            _, data = self.payload([job(script=script)])
            self.assertIn("looks like a command line", " ".join(data["findings"]), repr(script))

    def test_real_scripts_are_not_command_lines(self):
        """Regression guard: an existing file with a space, a plain missing name, a directory, a path outside."""
        scripts = self.home / "scripts"
        scripts.mkdir()
        (scripts / "my check.sh").write_text("true\n", encoding="utf-8")
        (scripts / "adir").mkdir()
        result, data = self.payload([job(script="my check.sh")])
        self.assertEqual(result.returncode, 0, data["findings"])
        for script, expected in (("missing.py", "script not found"), ("adir", "not a file"),
                                 ("../out side.py", "script resolves outside")):
            _, data = self.payload([job(script=script)])
            findings = " ".join(data["findings"])
            self.assertIn(expected, findings, script)
            self.assertNotIn("command line", findings, script)
            self.assertNotIn("Path(", findings, script)  # a plain path, never a repr

    def test_parked_bot_chat_delivery_is_note(self):
        self.executions_db(rows=[("e1", "daily", "completed", datetime_iso(-600), None, datetime_iso(-590),
                                  None, "failed")])
        for text in self.PARKED_TEXTS:
            parked = job(deliver="bot-chat:work", last_status="delivery_failed", last_delivery_error=text)
            result, data = self.payload([parked])
            self.assertEqual(result.returncode, 0, (text, data["findings"]))
            self.assertIn("parked until the target profile's gateway runs", " ".join(data["notes"]))
        # A real delivery failure is a finding, also next to a parked one on another target.
        for text in ("chat not found", f"{self.PARKED_TEXTS[1]}; telegram: chat not found"):
            result, data = self.payload([dict(parked, last_delivery_error=text)])
            self.assertEqual(result.returncode, 1, text)
            self.assertIn("not delivered — ", " ".join(data["findings"]))
            self.assertIn("chat not found", " ".join(data["findings"]))

    def test_builtin_finding_says_which_part_is_a_parked_delivery(self):
        """The built-in doctor calls a recorded parked delivery "not delivered" and exits with 1. Its verdict stays
        a finding, for it may have found something else as well, but the parked part must be named as expected."""
        launcher, _ = self.fake_hermes(1)
        parked = job(deliver="bot-chat:work", last_status="delivery_failed", last_delivery_error=self.PARKED_TEXTS[1])
        result, data = self.payload([parked], environment={"HERMES_BIN": str(launcher)})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(data["findings"]), 1, data["findings"])
        self.assertIn('"not delivered" line for daily "Daily summary" is a bot-chat delivery parked on purpose',
                      data["findings"][0])
        _, data = self.payload([job()], environment={"HERMES_BIN": str(launcher)})
        self.assertNotIn("parked", " ".join(data["findings"]))

    def test_stale_queued_bot_chat_delivery_points_at_the_target_profile(self):
        """What 1.0.8 stores for a parked or unanswered bot-chat output: `delivery_queued` plus the receipt."""
        waiting = job(deliver="bot-chat:work", last_status="delivery_queued", last_delivery_error=None,
                      last_delivery_queued={"bot-chat:work": {"status": "queued", "delivery_id": "3f2a9c1d7e44"}})
        self.executions_db(rows=[self.queued_run()])
        result, data = self.payload([waiting])
        self.assertEqual(result.returncode, 0, data["findings"])
        self.assertIn("check the target profile's gateway, do not resend", " ".join(data["notes"]))

    def test_host_store_errors_are_shared_fault(self):
        """Regression guard: 0.22.4 host errors are real faults, never treated as restarts."""
        for error in ("Canonical cron session store acquisition timed out",
                      "Cron admission missing: the owner never admitted this fire"):
            self.executions_db(rows=self.failed_runs([(name, 300, error) for name in ("daily", "tick", "backup")]))
            _, data = self.payload([job()])
            self.assertEqual(len(data["shared_failures"]), 1, error)
            (self.home / "cron" / "executions.db").unlink()

    def test_new_job_fields_do_not_crash(self):
        """Regression guard: 0.22.4 bookkeeping fields, well-formed or broken."""
        for extra in ({"canonical_completions": ["e1", "e2"], "pending_slot": "2026-10-22T09:00:00+07:00",
                       "last_delivery_queued": {"canonical": {"status": "queued", "execution_id": "e2"}}},
                      {"canonical_completions": "e1", "pending_slot": 5, "last_delivery_queued": ["x"]}):
            result, data = self.payload([job(**extra)])
            self.assertEqual(result.returncode, 0, (extra, data["findings"]))

    # --- one profile for the doctor and the built-in check ----------------------------------------

    def core_hermes(self):
        """A stand-in for the real launcher that picks its home as Hermes 0.21.5–1.1.2 does
        (`_apply_profile_override`) and answers in the format of `hermes cron doctor`. Writes that home
        to checked.json."""
        return self.fake_hermes(0, output="", before=f'''
import os, pathlib, re
from datetime import datetime, timezone
args, env = sys.argv[1:], os.environ
home = pathlib.Path(env["HERMES_HOME"])
in_profile = home.parent.name == "profiles"
root = home.parent.parent if in_profile else home
name = args[args.index("--profile") + 1].strip().lower() if "--profile" in args else None
pinned = (env.get("HERMES_SUPERVISED_CHILD") or env.get("HERMES_S6_SUPERVISED_CHILD")
          or any(env.get(key, "").strip().lower() in ("1", "true", "yes", "on")
                 for key in ("HERMES_GATEWAY_EXTERNAL_SUPERVISOR", "HERMES_GATEWAY_PROFILE_PIN")))
if name is None and not in_profile and not pinned:
    try:
        name = (root / "active_profile").read_text(encoding="utf-8-sig").strip() or None
    except (OSError, UnicodeDecodeError):
        pass
if name is not None:
    name = name.lower()
    home = root if name == "default" else root / "profiles" / name
    if not home.is_dir():
        sys.exit(f"Error: Saved profile {{name!r}} no longer exists.")
json.dump(str(home), open({str(self.home / "checked.json")!r}, "w"))
found = []
for job in json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]:
    if not job.get("enabled", True) or job.get("state") in ("paused", "completed"):
        continue
    issues = []
    if job.get("last_status") not in (None, "ok", "delivery_failed", "delivery_queued"):
        issues.append("last run failed: " + str(job.get("last_error") or "unknown error"))
    if job.get("last_delivery_error"):
        issues.append("last run finished but the result was not delivered (" + job["last_delivery_error"] + ").")
    if datetime.fromisoformat(job["next_run_at"]) < datetime.now(timezone.utc):
        issues.append("next_run_at is 2.0h overdue — job is not firing (is the scheduler running?)")
    if issues:
        found.append((job, issues))
sys.stdout.reconfigure(encoding="utf-8")
if not found:
    print("✓ Cron doctor found no issues")
    sys.exit(0)
print(f"Cron doctor found {{sum(len(issues) for _, issues in found)}} issue(s) across {{len(found)}} job(s):\\n")
for job, issues in found:
    print(f"  \\x1b[33m{{job['id']}}\\x1b[0m {{job['name']}}")
    for issue in issues:
        print(f"    - {{issue}}")
print("\\nReview the findings above, then run `hermes cron doctor` again.")
sys.exit(1)
''')[0]

    def checked_home(self):
        return Path(json.loads((self.home / "checked.json").read_text(encoding="utf-8")))

    def test_doctor_and_builtin_check_the_same_profile(self):
        """`hermes profile use work` sends every bare `hermes` command to work, and the built-in check's
        verdict replaces our basic checks: reading another home than it did hides a broken job."""
        work = self.profile_home("work")
        other = self.profile_home("other")
        launcher = str(self.core_hermes())
        sticky = self.home / "active_profile"
        for content, environment, arguments, expected in (
                (b"work\n", {}, (), work),
                (b"Work", {}, (), work),
                (b"\xef\xbb\xbfwork\r\n", {}, (), work),                        # saved by a Windows editor
                (b"default", {}, (), self.home),
                (b"DEFAULT\n", {}, (), self.home),
                (b"", {}, (), self.home),
                (b" \n", {}, (), self.home),
                (b"\xff\xfew\x00o\x00r\x00k\x00", {}, (), self.home),           # not UTF-8: Hermes ignores it
                (None, {}, (), self.home),
                (b"work", {"HERMES_HOME": str(other)}, (), other),              # inside another profile
                (b"work", {"HERMES_SUPERVISED_CHILD": "1"}, (), self.home),     # a terminal of the root gateway
                (b"work", {"HERMES_GATEWAY_PROFILE_PIN": "1"}, (), self.home),
                (b"work", {"HERMES_GATEWAY_EXTERNAL_SUPERVISOR": "0"}, (), work),
                (b"work", {}, ("--profile", "default"), self.home),
                (b"work", {}, ("--profile", "other"), other)):
            case = (content, environment, arguments)
            if content is None:
                sticky.unlink()
            else:
                sticky.write_bytes(content)
            result, data = self.payload([job()], *arguments, environment={"HERMES_BIN": launcher, **environment})
            self.assertEqual(result.returncode, 0, (case, result.stdout))
            self.assertEqual(self.checked_home(), expected, case)
            self.assertEqual([item["id"] for item in data["jobs"]],
                             ["daily" if expected == self.home else f"{expected.name}-job"], case)
            self.assertEqual(Path(data["home"]), expected, case)
            self.assertEqual(data["profile"], "default" if expected == self.home else expected.name, case)

    def test_broken_job_is_found_whatever_profile_is_active(self):
        """The reproduced case: the root job failed and is overdue, the active profile is healthy. Asking for
        the root must name the fault, and a check of the active profile must say that this is what it checked."""
        broken = job(last_status="error", last_error="model down", next_run_at=datetime_iso(-7200))
        self.profile_home("work")
        (self.home / "active_profile").write_text("work", encoding="utf-8")
        environment = {"HERMES_BIN": str(self.core_hermes())}
        result, data = self.payload([broken], environment=environment)
        self.assertEqual([item["id"] for item in data["jobs"]], ["work-job"])
        shown = self.run_doctor([broken], environment=environment).stdout
        self.assertIn(f"profile work (active_profile): {self.home / 'profiles' / 'work'}", shown)
        result = self.run_doctor([broken], "--profile", "default", environment=environment)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("last run failed: model down", result.stdout)
        # --job reads the same home as the general check.
        self.assertEqual(self.run_doctor([broken], "--job", "work-job").returncode, 0)
        missing = self.run_doctor([broken], "--job", "daily")
        self.assertEqual(missing.returncode, 3)
        self.assertIn("profile work (active_profile)", missing.stdout)

    def test_active_profile_that_is_gone_or_invalid_is_exit_two(self):
        """Hermes refuses every command then. Falling back to the root would check jobs nobody asked about."""
        for name in ("gone", "../x", "two words", "work\nother"):
            (self.home / "active_profile").write_text(name, encoding="utf-8")
            result, data = self.payload([job()])
            self.assertEqual(result.returncode, 2, name)
            self.assertIn("hermes profile use default", data["error"])
            self.assertEqual(self.run_doctor([job()], "--profile", "default").returncode, 0, name)

    # --- expected stops -----------------------------------------------------------------------------

    def held(self, **overrides):
        return job(**{**dict(last_status="error", last_error="AuthError: usage limit, retry after 3600s",
                             quota_hold_until=datetime_iso(3600), next_run_at=datetime_iso(3600)), **overrides})

    def test_quota_hold_and_cancelled_run_are_no_fault_with_the_builtin_doctor(self):
        """The built-in check calls both "last run failed" and exits with 1; the documentation says that
        neither is a fault. Hermes stores a cancelled run without an error text."""
        environment = {"HERMES_BIN": str(self.core_hermes())}
        cancelled = job(id="stopped", last_status="cancelled", last_error=None)
        for jobs in ([self.held()], [cancelled], [self.held(), cancelled, job(id="fine")]):
            result, data = self.payload(jobs, environment=environment)
            self.assertEqual(data["builtin"]["exit_code"], 1)
            self.assertEqual(result.returncode, 0, data["findings"])
            for item in jobs[:2]:
                self.assertIn(item["id"], " ".join(data["notes"]))

    def test_real_fault_next_to_an_expected_stop_stays_a_finding(self):
        environment = {"HERMES_BIN": str(self.core_hermes())}
        cancelled = job(id="stopped", last_status="cancelled", last_error=None)
        broken = job(id="broken", last_status="error", last_error="boom")
        for jobs in ([self.held(), broken],
                     [cancelled, broken],
                     [dict(cancelled, next_run_at=datetime_iso(-7200))],        # the stopped job itself is overdue
                     [self.held(last_delivery_error="chat not found")],
                     [self.held(quota_hold_until=datetime_iso(-60))]):          # the hold is over
            result, data = self.payload(jobs, environment=environment)
            self.assertEqual(result.returncode, 1, jobs)
            self.assertIn("built-in `hermes cron doctor` reported issues", " ".join(data["findings"]))
        # An answer that does not list its issues cannot be explained away.
        launcher, _ = self.fake_hermes(1)
        self.assertEqual(self.run_doctor([self.held()], environment={"HERMES_BIN": str(launcher)}).returncode, 1)

    def test_traces_of_a_quota_hold_are_notes_but_other_failures_are_not(self):
        """A held run also counts in failure_streak and opens an incident, so a real store shows all three."""
        quota, now = self.held()["last_error"], datetime_iso(-60)
        names = ("daily", "second", "third")
        held = [self.held(id=name, failure_streak=2) for name in names]
        incidents = [(f"i-{name}", name, "s", "alerted", quota.replace("3600", "3590"), now, now) for name in names]
        self.executions_db(rows=self.failed_runs([(name, 60, quota) for name in names]), incidents=incidents)
        result, data = self.payload(held)
        self.assertEqual(result.returncode, 0, data["findings"])
        notes = " ".join(data["notes"])
        for trace in ("2 failed runs in a row", "i-daily", "the same error failed 3 jobs"):
            self.assertIn(trace, notes)
        self.assertEqual(self.run_doctor(held, "--job", "daily").returncode, 0)
        # An earlier failure with another cause has an incident of its own.
        connection = sqlite3.connect(self.home / "cron" / "executions.db")
        connection.execute("insert into cron_incidents values ('i-real', 'daily', 's', 'alerted', 'disk gone', ?, ?)",
                           (now, now))
        connection.commit()
        connection.close()
        result, data = self.payload(held)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(data["findings"]), 1, data["findings"])
        self.assertIn("disk gone", data["findings"][0])
        # The hold is over for one job: its failures count again, and the shared error with them.
        result, data = self.payload([held[0], held[1], dict(held[2], quota_hold_until=datetime_iso(-60))])
        findings = " ".join(data["findings"])
        self.assertIn("i-third", findings)
        self.assertIn("2 failed runs in a row", findings)
        self.assertIn("the same error failed 3 jobs", findings)

    def test_failure_that_only_starts_like_the_quota_hold_stays_a_finding(self):
        """Two tracebacks often share a long beginning and differ in their last line."""
        stack = "Traceback (most recent call last): " + "File agent/run.py in call_model; " * 10
        now = datetime_iso(-60)
        for ending, code in (("RateLimitError: retry after 3590s", 0), ("AuthenticationError: key revoked", 1)):
            self.executions_db(incidents=[("i1", "daily", "s", "alerted", stack + ending, now, now)])
            result, data = self.payload([self.held(last_error=stack + "RateLimitError: retry after 3600s")])
            self.assertEqual(result.returncode, code, data["findings"])
            (self.home / "cron" / "executions.db").unlink()

    def rerun(self, key, at, **overrides):
        """A job as Hermes stores it while a re-run is planned: `unreachable_retry` of a recurring job (0.21.6+),
        `oneshot_retry` of a one-time job that may run late (after 1.1.2), which moves its own time as well."""
        fields = dict(last_status="error", last_error="APIConnectionError: Connection error.", next_run_at=at)
        if key == "oneshot_retry":
            fields.update(schedule={"kind": "once", "run_at": at, "display": "once"}, catch_up=True,
                          repeat={"times": 1, "completed": 0}, oneshot_retry={"attempt": 2, "at": at})
        else:
            fields[key] = {"attempt": 2, "at": at, "expr": "0 9 * * 1-5", "cause": "model_unreachable"}
        return job(**{**fields, **overrides})

    def test_planned_rerun_is_named_next_to_the_failure(self):
        """Hermes holds the failure notice back while it re-runs the job itself. Whoever looks meanwhile sees a
        failed job and would start it by hand. The failure stays a finding: nobody knows yet how it ends."""
        at = datetime_iso(600)
        for key in ("unreachable_retry", "oneshot_retry"):
            result, data = self.payload([self.rerun(key, at)])
            self.assertEqual(result.returncode, 1, key)
            self.assertIn("Connection error", " ".join(data["findings"]))
            self.assertIn(f"runs it again by itself at {at} (re-run 2)", " ".join(data["notes"]), key)
            self.assertIn("runs it again by itself", self.run_doctor([self.rerun(key, at)], "--job", "daily").stdout)

    def test_run_that_was_lost_is_a_finding(self):
        """The gateway died in the middle of a run: Hermes books it as `unknown` and leaves the job as the run before
        it did. Nobody got the result, and what the run had done by then nobody knows."""
        lost = ("e2", "daily", "unknown", datetime_iso(-600), datetime_iso(-600), datetime_iso(-300),
                "Scheduler restarted after this execution's owner exited", None)
        before, after = datetime_iso(-86_400), datetime_iso(-60)
        for run, overrides, expected in (
                (lost, {"last_run_at": before}, 1),
                (lost, {"last_run_at": None}, 1),
                (lost, {"last_run_at": after}, 0),                                       # a later run has ended
                ((*lost[:-1], "delivered"), {"last_run_at": before}, 0),                 # its result came
                (lost, {"last_run_at": before, "enabled": False, "state": "paused", "paused_at": after}, 0)):
            (self.home / "cron" / "executions.db").unlink(missing_ok=True)
            self.executions_db(rows=[("e1", "daily", "completed", before, before, before, "", "delivered"), run])
            for arguments in ((), ("--job", "daily")):
                result, data = self.payload([job(**overrides)], *arguments)
                self.assertEqual(result.returncode, expected, (run, overrides, arguments, data))
                self.assertEqual("has no result" in result.stdout, bool(expected), (run, overrides, arguments))

    def test_only_an_error_is_excused_by_a_quota_hold(self):
        """A run by hand during a hold may be refused for a missing key: that stays when the window opens."""
        result, data = self.payload([self.held(last_status="blocked_config", last_error="no API key for provider-y")])
        self.assertEqual(result.returncode, 1, data)
        self.assertIn("no API key for provider-y", " ".join(data["findings"]))

    def test_unverified_delivery_shows_without_the_builtin_doctor(self):
        for value in (["slack:123"], "slack:123"):
            result, data = self.payload([job(last_delivery_unverified=value)])
            self.assertEqual(result.returncode, 1, data)
            self.assertIn("slack:123", " ".join(data["findings"]))
        self.assertEqual(self.payload([job(last_delivery_unverified=None)])[0].returncode, 0)

    def test_rerun_note_claims_no_cause(self):
        """A run by hand that fails for a reason of its own leaves the planned re-run in place (after 1.1.2,
        cron/unreachable_retry.py, keep_retry): the re-run comes, but the last error is not why."""
        at = datetime_iso(600)
        _, data = self.payload([self.rerun("unreachable_retry", at, last_error="KeyError: 'feed'",
                                           unreachable_retry={"at": at, "expr": "0 9 * * 1-5"})])
        notes = " ".join(data["notes"])
        self.assertIn(f"runs it again by itself at {at}", notes)
        self.assertNotIn("did not reach", notes)
        self.assertNotIn("None", notes)
        self.assertIn("KeyError: 'feed'", " ".join(data["findings"]))

    def test_rerun_that_is_not_coming_is_not_promised(self):
        past, soon = datetime_iso(-60), datetime_iso(600)
        for broken in (self.rerun("unreachable_retry", past),                              # its time has passed
                       self.rerun("unreachable_retry", soon, next_run_at=datetime_iso(60)),  # the schedule moved on
                       self.rerun("unreachable_retry", soon, enabled=False, state="paused", paused_at=past),
                       self.rerun("unreachable_retry", soon, unreachable_retry="2"),
                       self.rerun("unreachable_retry", soon, unreachable_retry={"attempt": 2, "at": None}),
                       self.rerun("unreachable_retry", soon, unreachable_retry={"attempt": [], "at": 5})):
            result, data = self.payload([broken])
            self.assertNotIn("by itself at", " ".join(data["notes"]), broken)

    # --- hostile text and damaged files -------------------------------------------------------------

    def test_control_characters_cannot_forge_the_report(self):
        """Names and error texts come from outside (a provider's answer, a script's output)."""
        forged = "x\x1b[2J\r\n\n== Findings ==\n  ✅ none\x07\x9b1A\u2028"
        broken = job(name=forged, last_status="error", last_error=forged, next_run_at=datetime_iso(-7200))
        self.executions_db(rows=[("e1", "daily", "failed", datetime_iso(-60), None, None, forged, None)],
                           incidents=[("i1", "daily", "s", "alerted", forged, "", datetime_iso(-60))])
        self.stamp("ticker_last_error", f"{time.time() + 1}\nboom\x1b[1A\x07")
        for arguments, environment in (((), {}), (("--job", "daily"), {}),
                                       ((), {"HERMES_BIN": str(self.core_hermes())})):
            result = self.run_doctor([broken], *arguments, environment=environment)
            self.assertEqual(result.returncode, 1)
            self.assertEqual([char for char in result.stdout if not char.isprintable() and char != "\n"], [],
                             (arguments, environment))
            lines = result.stdout.splitlines()
            self.assertLessEqual(lines.count("== Findings =="), 1)
            self.assertNotIn("  ✅ none", lines)
            self.assertIn("\\x1b[2J\\r\\n", result.stdout)

    def test_half_a_character_or_an_odd_pid_ends_no_report(self):
        """JSON may hold one half of an emoji cut in two, and a damaged stamp may hold a digit that is no number."""
        cut = job(name="news \ud83d", last_status="error", last_error="bad \ud83d")
        for arguments in ((), ("--job", "daily"), ("--json",), ("--job", "daily", "--json")):
            result = self.run_doctor([cut], *arguments)
            self.assertEqual((result.returncode, result.stderr), (1, ""), arguments)
            self.assertIn("bad \\ud83d", result.stdout)
        self.assertEqual(self.payload([cut])[1]["jobs"][0]["name"], "news \ud83d")
        for pid in ("\u00b2", "9" * 5000, "-1"):
            result, data = self.payload([job()], heartbeat=f"{time.time()} {pid}")
            self.assertEqual(result.returncode, 0, data)

    def test_deeply_nested_jobs_file_is_exit_two_not_traceback(self):
        """Each Python has its own depth limits, and writing JSON fails earlier than reading it: a depth that
        was read may end either way, but never in a traceback with the exit code of a finding."""
        for depth in (1_500, 20_000, 100_000):
            nested = '{"jobs": [{"id": "daily", "name": "x", "schedule": ' + "[" * depth + "]" * depth + "}]}"
            (self.home / "cron" / "jobs.json").write_text(nested, encoding="utf-8")
            for arguments in ((), ("--json",), ("--job", "daily"), ("--job", "daily", "--json")):
                result = self.run_doctor([], *arguments, write=False)
                self.assertNotIn("Traceback", result.stderr, (depth, arguments))
                if depth == 100_000 or result.returncode != 1:
                    self.assertEqual(result.returncode, 2, (depth, arguments))
                    self.assertIn("nested too deeply", result.stdout)


if __name__ == "__main__":
    unittest.main()
