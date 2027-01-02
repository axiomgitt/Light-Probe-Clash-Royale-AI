"""Session-owned replay jobs. Only the controller thread publishes their completion."""
import copy
from concurrent.futures import Future
from pathlib import Path
import threading
import time

from .autoplay import atomic_json


class ReplayExports:
    def __init__(self):
        self.jobs = []
        self.failures = []

    def submit(self, folder, result, exporter=None):
        if exporter is None:
            from .live_replay import export
            exporter = export
        folder = Path(folder)
        original = copy.deepcopy(result)
        replay = dict(path=str(folder / 'replay' / 'replay.json'), pending=True)
        result['replay'] = replay
        try:
            atomic_json(folder / 'result.json', result)
        except Exception as error:
            self._fail(folder, result, replay, 'Replay metadata could not be saved: ' + str(error))
            return
        future, done = Future(), threading.Event()
        job = dict(folder=folder, result=result, replay=replay, future=future, done=done)
        self.jobs.append(job)

        def work():
            try:
                future.set_result(exporter(folder, result_override=original))
            except BaseException as error:
                future.set_exception(error)
            finally:
                done.set()
        # A hung export must not keep a stopped controller process alive. Pending jobs are
        # finalized or explicitly marked interrupted by close(), never silently abandoned.
        thread = threading.Thread(target=work, name='replay-export-' + folder.name, daemon=True)
        try:
            thread.start()
        except BaseException as error:
            future.set_exception(error)
            done.set()

    def _fail(self, folder, result, replay, error):
        result['replay_export_error'] = str(error)
        replay.pop('pending', None)
        replay['failed'] = True
        self.failures.append(dict(folder=str(folder), error=str(error)))
        try:
            atomic_json(folder / 'replay-export-error.json', dict(error=str(error), source_events_preserved=True))
        except Exception:
            pass

    def _publish(self, job, error=None):
        result, replay, folder = job['result'], job['replay'], job['folder']
        if error is None:
            try:
                finished = job['future'].result()
                if not isinstance(finished, dict):
                    error = 'Replay exporter returned an invalid result.'
            except BaseException as failure:
                error = str(failure) or type(failure).__name__
        if error is not None:
            self._fail(folder, result, replay, error)
        else:
            replay.clear()
            replay.update(finished)
        try:
            atomic_json(folder / 'result.json', result)
        except Exception as failure:
            self._fail(folder, result, replay, 'Replay metadata could not be saved: ' + str(failure))

    def collect(self):
        for job in list(self.jobs):
            if job['done'].is_set():
                self._publish(job)
                self.jobs.remove(job)

    def take_failures(self):
        failures, self.failures = self.failures, []
        return failures

    def wait(self, *, timeout=120., stop=None):
        deadline = time.monotonic() + timeout
        while self.jobs:
            # Collection and mutation stay on the calling/controller thread.
            self.collect()
            if not self.jobs:
                return True
            if stop is not None and stop():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self.jobs[0]['done'].wait(min(.05, remaining))
        return True

    def close(self, *, stopping=False, stop=None):
        complete = self.wait(timeout=.5 if stopping else 120., stop=None if stopping else stop)
        if not complete:
            for job in list(self.jobs):
                self._publish(job, 'Replay export interrupted; original match events are preserved.')
                self.jobs.remove(job)
        self.collect()
        return self.take_failures()
