"""Read-only official-client observation development. No game controls."""
import argparse
import json
from pathlib import Path
import time
from . import fine_clock
import re
import subprocess
try:
    from .device import Device, PACKAGE, run, CommandAborted
except ImportError:
    Device = PACKAGE = run = None
    class CommandAborted(RuntimeError): pass
try:
    from .inguest_reader import ARM64_REOPEN_AFTER_S, HELPER as INGUEST_HELPER, REOPEN_AFTER_S, InGuestStream, stream_supported
except ImportError:
    ARM64_REOPEN_AFTER_S = INGUEST_HELPER = REOPEN_AFTER_S = InGuestStream = stream_supported = None
from .game_build import layout
from .tower_types import KING_TOWERS


class ObserverHelperError(ValueError):
    """Raised when an installed Android observer helper binary is missing or its digest does not match."""


def rows(text):
    return [json.loads(s) for s in text.splitlines() if s.startswith('{')]


def verify_search(report,mode):
    summaries=[r for r in report['rows'] if r.get('kind')=='search_summary' and r.get('mode')==mode]
    if len(summaries)!=1:raise ValueError('Observer search completeness is unavailable. Update the observer helpers from Setup.')
    summary=summaries[0]
    if summary.get('complete') is not True or summary.get('reason')!='complete':
        message='Observer search incomplete ('+mode+': '+str(summary.get('reason','unknown'))+'). No battle identity accepted.'
        if summary.get('reason')=='candidate_limit':message+=' Close and reopen Clash Royale, wait for its main screen, then try again.'
        raise ValueError(message)


PREFLIGHT_START_GRACE_S=1.5   # rooted ADB preflight: adb.exe + su start-up and the summary's trip back
SCAN_BUDGET_S=12.0            # the helper's own search cap (its budget argument), as the lobby preflight uses it
SCAN_BUDGET_MAX_S=20.0        # a PC whose scans keep running out of time gets this much, in steps of SCAN_BUDGET_STEP_S
SCAN_BUDGET_STEP_S=4.0
SEARCH_MODES=('scan','worldscan','statefind','worldstate')
# Device serial -> the helper search budget (s) its searches have grown to. A Reader lives for one game (the automatic
# session builds a new one each time), so without this a slow PC would start every game at 12 s again. This process only;
# numbers keyed by the local device name, never sent anywhere.
_PATIENCE={}
_PROBED=set()   # serials whose adb/su latency was measured already: once per device per process


def reset_patience():
    _PATIENCE.clear()
    _PROBED.clear()
SLOW_EVIDENCE_S=5.0           # a search that ran this long without finishing is a slow PC; a timeout the attempt's own
                              # deadline cut shorter says nothing about the PC (the arena grace cuts attempts to a second or two)

# Customer-safe text for an observer command that ran out of time: no adb command, device name, install path or game
# build. The app translates it (desktop-ui/src/lib/i18n.ts localizeConnectionDetail); change both together.
OBSERVER_BUSY_MESSAGE=('Light AI is still connecting to the game. Your PC or MuMu looks busy: '
                       'close other programs or give MuMu more CPU/RAM.')
OBSERVER_HUNG_MESSAGE=('Light AI cannot reach MuMu right now. Check that MuMu is open and not frozen; '
                       'restarting MuMu usually fixes it.')   # adb did not answer a bare command either
OBSERVER_SLOW_READ_MESSAGE=('Light AI is reading the game slowly. Your PC or MuMu looks busy: '
                            'close other programs or give MuMu more CPU/RAM.')   # a state read timed out


class ObserverTimeout(subprocess.TimeoutExpired):
    """An observer command ran out of time. It is still a TimeoutExpired, so every caller that retries on one keeps
    working, but str() is the customer-safe text and `cmd` holds only the mode: the raw adb command (device, path,
    game build) never reaches the screen or the logs. stage/elapsed_s/timeout_s/budget_s are the telemetry."""
    def __init__(self,mode,timeout,elapsed_s,budget_s):
        super().__init__(['observer',str(mode)],timeout)
        self.stage=str(mode);self.elapsed_s=elapsed_s;self.budget_s=budget_s
        self.hung=False   # set when adb itself did not answer a bare command right after: a stalled device, not a slow PC

    @property
    def slow(self):
        """True when a search ran for SLOW_EVIDENCE_S or more without finishing (not merely cut short by a deadline)."""
        return not self.hung and self.stage in SEARCH_MODES and float(self.timeout or 0)>=SLOW_EVIDENCE_S+.25

    def __str__(self):
        if self.hung:return OBSERVER_HUNG_MESSAGE
        return OBSERVER_SLOW_READ_MESSAGE if self.stage in ('state','read','world','vector') else OBSERVER_BUSY_MESSAGE

    def telemetry(self):
        """Numbers only: which helper step, how long it ran, the limit it had, and what the attempt had left."""
        def r(v):return None if v is None else round(float(v),2)
        return dict(stage=self.stage,elapsed_s=r(self.elapsed_s),timeout_s=r(self.timeout),budget_s=r(self.budget_s))


def search_progress(report,mode):
    """' Searched X of Y MB in Z s.' from a search summary (support diagnostics), '' when it is missing."""
    try:
        summary=next(r for r in report['rows'] if r.get('kind')=='search_summary' and r.get('mode')==mode)
        used,limit=summary.get('scanned_bytes'),summary.get('byte_limit')
        if type(used) is not int or type(limit) is not int:return ''
        planned=summary.get('planned_bytes')   # PC RAM observer: the heap a full pass reads, when known
        if type(planned) is int and 0<planned<=limit and used<=planned and summary.get('reason')!='byte_limit':limit=planned
        text=f' Searched {used//(1024*1024)} of {limit//(1024*1024)} MB'
        if type(report.get('started_ns')) is int and type(report.get('ended_ns')) is int:
            text+=f' in {(report["ended_ns"]-report["started_ns"])/1e9:.1f} s'
        text+='.'
        found,cap,stale=summary.get('candidate_count'),summary.get('candidate_cap'),summary.get('stale_skipped')
        if type(found) is int and type(cap) is int and type(stale) is int:
            text+=f' Live candidates {found} of {cap}, {stale} stale skipped.'   # counts only, no addresses
        return text
    except Exception:
        return ''


# What the player can do when the game's memory was read too slowly to finish the search (a busy or slow PC).
# The app translates it (desktop-ui/src/lib/i18n.ts localizeObserverSearch); change both together.
SLOW_SEARCH_ADVICE=(' Your PC read the game too slowly. Close other heavy programs (browsers, games, screen recorders), '
                    'plug in your laptop, give MuMu 4 or more CPU cores if you play on MuMu, then press Start again.')


def slow_search_advice(error):
    """SLOW_SEARCH_ADVICE for a search that ran out of time, '' for any other failure."""
    return SLOW_SEARCH_ADVICE if '(scan: time_limit)' in str(error) else ''


def split_world_state(report):
    """Keep world discovery rows separate from the state snapshot's own world row."""
    for index,row in enumerate(report['rows']):
        if row.get('kind')=='search_summary' and row.get('mode')=='worldscan':
            return dict(report,rows=report['rows'][:index+1]),dict(report,rows=report['rows'][index+1:])
    return report,dict(report,rows=[])


# Screen vision is no longer a customer observer (2026-12-05): no message names it any more. The old hint text is kept
# only so a message that still carries it (an older log, a stale stop reason) is stripped.
MAC_VISION_HINT=' On Mac, switch Settings -> Advanced -> Observer method to Screen vision to play right now.'

# What Screen vision gets past: it needs no root, observer helpers, memory search or a calibrated game version.
# Display, Android version, RAM and a missing game stop Screen vision too, so those never get the hint.
_VISION_DOES_NOT_FIX=('calibration mismatch','cannot read official client version','installed base apk missing',
                      'not installed','dpi','resolution',' gb ram','android 1','unknown card',
                      'bundle file missing','bundled observer is missing','extract the complete download',
                      'offline','unauthorized','not connected')   # app files and adb stop Screen vision too
_VISION_FIXES=('root','observer','helper','offsets','official game library','libg','in-guest','not calibrated',
               'unsupported official client version','adapter update','memory search','native observation',
               'snapshot crossed')


def screen_vision_fixes(message):
    text=str(message).replace(MAC_VISION_HINT,'').lower()
    return not any(w in text for w in _VISION_DOES_NOT_FIX) and any(w in text for w in _VISION_FIXES)


def mac_vision_hint(message):
    """A Mac Root memory failure, as is: Screen vision is no longer offered, so nothing is appended (an old hint is
    removed)."""
    return str(message).replace(MAC_VISION_HINT,'')


class Reader:
    def __init__(self, own=1, early_deployments=False, combat_fields=False, device=None):
        self.device=device if device is not None else Device()
        self.pid=self.device.call('shell','pidof',PACKAGE)
        if not self.pid.isdecimal(): raise ValueError('Ambiguous official game PID')
        if own not in (0,1): raise ValueError('Bad owner')
        self.own=own
        self.process_start=None
        self.early_deployments=early_deployments
        self.combat_fields=combat_fields
        self.game_version=160635010
        self.abi='x86_64'
        self.fast=None   # FastIO of the battle, when started
        self.stream=None   # arm64 (Mac) only: the persistent in-guest reader
        self.stream_verified=False
        self._stream_failed_at=None
        self.stream_error=None
        budget=_PATIENCE.get(getattr(self.device,'serial',None))
        if budget:self.slow_scan_seen=True;self.scan_budget_s=budget   # this device's searches ran slow before

    MAC_VISION_HINT=MAC_VISION_HINT

    def _hint_on_mac(self,ex):
        # Mac (Root memory is the default since 2026-12-04): every refusal names the way back to playing, e.g.
        # after a Clash Royale update before its arm64 table is calibrated.
        # The reader's ABI (set by verify_build) or the device's saved one. Never a new getprop here: a flaky adb
        # during a failure would save 'x86_64' for the session (Device.abi).
        if 'arm64-v8a' in (getattr(self,'abi',None),getattr(getattr(self,'device',None),'_abi',None)) and screen_vision_fixes(ex):ex.args=(mac_vision_hint(str(ex)),)+tuple(ex.args[1:])

    def verify_build(self, allow_unvalidated=False, verify_helpers=True):
        try:
            return self._verify_build(allow_unvalidated,verify_helpers)
        except ValueError as ex:
            self._hint_on_mac(ex)
            raise

    def _verify_build(self, allow_unvalidated=False, verify_helpers=True):
        package=self.device.call('shell','dumpsys','package',PACKAGE)
        match=re.search(r'\bversionCode=(\d+)\b',package)
        if match is None:raise ValueError('Cannot read official client version')
        version=int(match.group(1))
        abi=self.device.abi() if hasattr(self.device,'abi') else 'x86_64'
        profile=layout(version,abi=abi)
        if abi=='arm64-v8a' and not profile.get('libg_sha256'):
            raise ValueError(f'ARM64 Root memory offsets for Clash Royale {version} are not calibrated yet. An app update will add them.')
        if not profile.get('adb_helper_supported',True):
            raise ValueError(
                f'Rooted ADB helper binaries for Clash Royale {version} are not bundled yet. '
                'On Windows, use the default no-root MuMu RAM observer (Hyper-V / Virtual Machine Platform enabled, 2+ GB RAM). '
                'On Mac, an app update will add them.'
            )
        base=next((s[8:] for s in self.device.call('shell','pm','path',PACKAGE).splitlines() if s.endswith('/base.apk')),None)
        if not base:raise ValueError('Installed base APK missing')
        apk_dir=base.rsplit('/',1)[0]
        if abi=='arm64-v8a':
            actual=None
            for candidate in (apk_dir+'/lib/arm64/libg.so',apk_dir+'/lib/arm64-v8a/libg.so'):
                try:
                    actual=self.device.call('shell','sha256sum',candidate).split()[0]
                    break
                except RuntimeError:
                    pass
            if not actual:raise ValueError('Installed ARM64 game library (libg.so) not found')
        else:
            library=apk_dir+'/lib/x86_64/libg.so'
            actual=self.device.call('shell','sha256sum',library).split()[0]
        expected=profile['libg_sha256']
        if actual!=expected:raise ValueError('Official game library changed; observation offsets must be revalidated')
        if not profile['autoplay_validated'] and not allow_unvalidated:
            raise ValueError(f'Game {version} observer verification is in progress. Autoplay remains paused.')
        from .setup_actions import helper_source
        def _verify_remote_helper(name, local, label, missing_local_msg):
            import hashlib
            if not local.exists():
                raise ValueError(missing_local_msg)
            expected_helper=hashlib.sha256(local.read_bytes()).hexdigest()
            try:
                parts=self.device.call('shell','sha256sum','/data/local/tmp/'+name).split()
            except RuntimeError as ex:
                raise ObserverHelperError(f'{label} missing or unreadable on device') from ex
            actual_helper=parts[0] if parts else ''
            if actual_helper!=expected_helper:
                raise ObserverHelperError(f'{label} identity changed')
        if verify_helpers and abi=='arm64-v8a':
            # Mac: every read goes through the persistent in-guest reader (RM_STRIP_TAGS). The one-off arm64 probes
            # are built without it and misread tagged heap pointers, so they are neither verified nor ever used.
            _verify_remote_helper(
                INGUEST_HELPER,
                helper_source(INGUEST_HELPER,abi),
                'Memory observer helper (in-guest stream)',
                'Memory observer missing. Update the app and install observers from Setup.',
            )
            self.stream_verified=True
        elif verify_helpers:
            _verify_remote_helper(
                'royalmind_memory_probe',
                helper_source('royalmind_memory_probe',abi),
                'Memory observer helper',
                'Memory observer missing. Update the app and install observers from Setup.',
            )
            if self.early_deployments:
                local=helper_source('royalmind_state_queue_probe',abi) if abi=='arm64-v8a' else Path('runtime/deployment-timing/state_queue_probe')
                if not local.exists():local=helper_source('royalmind_state_queue_probe',abi)
                _verify_remote_helper(
                    'royalmind_state_queue_probe',
                    local,
                    'Early deployment helper',
                    'Early deployment helper missing. Update the app and install observers from Setup.',
                )
            if self.combat_fields:
                _verify_remote_helper(
                    'royalmind_combat_probe',
                    helper_source('royalmind_combat_probe',abi),
                    'Combat observer',
                    'Combat observer missing. Update the app and install observers from Setup.',
                )
        self.game_version=version
        self.abi=abi
        return dict(version=version,abi=abi,libg_sha256=actual)

    def command(self,mode,address=None,*,deadline=None):
        """One helper read. A timeout is raised as ObserverTimeout (customer-safe text, numbers for telemetry); one
        on a search step also makes the next searches of this reader a little more patient (SCAN_BUDGET_*)."""
        started=time.monotonic()
        budget=None if deadline is None else max(0.0,deadline-started)
        try:
            return self._command(mode,address,deadline=deadline)
        except (ObserverTimeout,CommandAborted):
            raise
        except subprocess.TimeoutExpired as ex:
            error=ObserverTimeout(mode,ex.timeout,time.monotonic()-started,budget)
            if error.slow and not self._adb_responds():error.hung=True   # a stalled device is not a slow PC
            if error.slow:self.note_slow_scan()
            raise error from None

    def _adb_responds(self):
        """False only when a bare `adb shell true` does not answer twice in a row (4 s each) on a device that has not been seen
        slow before. A loaded MuMu can take a few seconds to answer while the killed scan's `su` is still running inside it, so
        one late answer, an error reply, a missing adb (tests, Mac stream) or an unknown device all count as answering: the PC
        is then judged slow. A reader that already saw slow searches (this device's patience) is never called hung."""
        if getattr(self,'slow_scan_seen',False):return True
        if not hasattr(self.device,'adb') or getattr(self,'abi','x86_64')=='arm64-v8a':return True
        for _ in range(2):
            try:
                run([self.device.adb,'-s',self.device.serial,'shell','true'],timeout=4,**self._abort_kwargs())   # Stop cuts it
            except CommandAborted:
                raise
            except subprocess.TimeoutExpired:
                continue
            except Exception:
                return True
            return True
        return False

    def note_slow_scan(self):
        """A search ran out of time: later searches of this reader get a longer helper budget (and the attach loop a longer
        grace), up to SCAN_BUDGET_MAX_S. A fast PC never gets here, so its budgets stay as they were."""
        self.slow_scan_seen=True
        self.scan_budget_s=min(SCAN_BUDGET_MAX_S,getattr(self,'scan_budget_s',SCAN_BUDGET_S)+SCAN_BUDGET_STEP_S)
        serial=getattr(getattr(self,'device',None),'serial',None)
        if serial is not None:_PATIENCE[serial]=self.scan_budget_s

    def note_scan_speed(self,scan):
        """A search that finished, but took most of its budget (3/4 and at least SLOW_EVIDENCE_S), says the PC is slow just as
        a failed one does: the next search, and the next game's, gets more room before it fails."""
        try:
            took=(scan['ended_ns']-scan['started_ns'])/1e9
        except (KeyError,TypeError):
            return
        budget=getattr(self,'last_scan_budget_ms',int(SCAN_BUDGET_S*1000))/1000
        if budget<SCAN_BUDGET_S:return   # a budget the attempt's deadline cut short says nothing about the PC
        if took>=max(SLOW_EVIDENCE_S,0.75*budget):
            self.note_slow_scan()
        elif took<SLOW_EVIDENCE_S and getattr(self,'scan_budget_s',SCAN_BUDGET_S)>SCAN_BUDGET_S:
            # A fast search on a patient reader: step the patience back down (and forget it at the plain budget), so one
            # slow game (a cold cache, an update running) does not keep the 20 s budget and 40 s grace for the whole run.
            lower=self.scan_budget_s-SCAN_BUDGET_STEP_S
            serial=getattr(getattr(self,'device',None),'serial',None)
            if lower<=SCAN_BUDGET_S:
                self.slow_scan_seen=False;self.scan_budget_s=SCAN_BUDGET_S
                _PATIENCE.pop(serial,None)
            else:
                self.scan_budget_s=lower
                if serial is not None:_PATIENCE[serial]=lower

    def probe_latency(self):
        """Once per reader, after a slow search: how long a bare adb round trip and a bare `su` start take (ms; None when
        one did not finish in 2 s). Tells a slow search apart from a slow adb connection or a slow root shell. Numbers only."""
        serial=getattr(self.device,'serial',None)
        if getattr(self,'_latency_probed',False) or serial in _PROBED or not hasattr(self.device,'adb') or getattr(self,'abi','x86_64')=='arm64-v8a':return {}
        self._latency_probed=True
        _PROBED.add(serial)   # a new Reader every game: the probe runs once per device, not once per game
        out={}
        # A device whose adb shell is already root has no `su` to time.
        for key,shell in (('adb_ms','true'),) if getattr(self.device,'_direct_root',False) else (('adb_ms','true'),('su_ms','su -c true')):
            started=time.monotonic()
            try:
                run([self.device.adb,'-s',self.device.serial,'shell',shell],timeout=2)
                out[key]=round((time.monotonic()-started)*1000)
            except Exception:
                out[key]=None
        return out

    def _command(self,mode,address=None,*,deadline=None):
        if mode not in ('scan','read','world','worldscan','state','statefind','worldstate','vector'): raise ValueError('Bad mode')
        args='stateq' if mode=='state' and self.early_deployments else mode
        helper='royalmind_state_queue_probe' if mode=='state' and self.early_deployments else 'royalmind_memory_probe'
        if mode=='state' and self.combat_fields:
            args='statec';helper='royalmind_combat_probe'
        if address is not None:
            args+=' '+hex(int(address,16))
            if mode in ('world','worldscan','state','statefind','worldstate'): args+=' '+str(self.own)
        started=fine_clock.now_ns()
        patient=max(0.0,getattr(self,'scan_budget_s',SCAN_BUDGET_S)-SCAN_BUDGET_S)   # 0 until a search ran out of time
        search=mode in SEARCH_MODES
        timeout=15+patient if search else 2
        if mode in ('scan','worldstate'):self.last_scan_budget_ms=int(1000*(SCAN_BUDGET_S+patient))   # the helper's default budget, without a deadline
        if deadline is not None:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('Observer attachment read deadline reached')
            if remaining<(15 if search else 2):patient=0   # squeezed below the plain timeout (lobby preflight 13.5 s): the plain budget
            timeout=min(timeout,remaining)
            if mode in ('scan','worldstate'):
                # Leave time for the helper's completion summary to arrive over ADB.
                budget_ms=min(int(1000*(SCAN_BUDGET_S+patient)),int((timeout-.25)*1000))
                if budget_ms<1:raise TimeoutError('Observer attachment read deadline reached')
                self.last_scan_budget_ms=budget_ms
                args+=' '+str(budget_ms)
        root=getattr(self.fast,'root',None) if getattr(self,'fast',None) else None
        build_ver=getattr(self,'game_version',None)
        env_prefix=f'LIGHTAI_CR_BUILD={int(build_ver)} ' if build_ver else ''
        cmd_line=f'{env_prefix}/data/local/tmp/{helper} {self.pid} {args}'
        stream=self._stream()
        text=None
        if stream is not None:
            try:
                status,text=stream.run(args,timeout,**self._abort_kwargs())
            except CommandAborted:
                raise
            except subprocess.TimeoutExpired:
                self.close_stream(failed=True,error=f'{mode} timed out after {timeout:g} s')
                raise
            except RuntimeError as ex:
                self.close_stream(failed=True,error=ex)   # the stream died: reopened on a later read (arm64: 1 s)
                text=None
            else:
                if status==6 and mode=='state':raise ValueError('Native observation was incomplete; discard snapshot')
                if status:raise RuntimeError(f'Command failed ({status}): {text[:400]}')
        if text is None and getattr(self,'abi','x86_64')=='arm64-v8a':
            # arm64 never falls back to the one-off helpers: they are built without RM_STRIP_TAGS and misread the
            # tagged heap, and each would start an adb process. The read fails; the stream reopens shortly.
            message='In-guest reader unavailable ('+(getattr(self,'stream_error',None) or 'not verified')+').'
            raise RuntimeError(mac_vision_hint(message) if screen_vision_fixes(message) else message)
        if text is None and root is not None and not root.closed:
            # The battle's persistent root shell: no adb.exe or su start per read.
            status,text=root.run(cmd_line,timeout)
            if status==6 and mode=='state':raise ValueError('Native observation was incomplete; discard snapshot')
            if status:raise RuntimeError(f'Command failed ({status}): {text[:400]}')
        elif text is None:
            try:
                if getattr(self.device,'_direct_root',False) and hasattr(self.device,'root_shell'):
                    text=self.device.root_shell(cmd_line,timeout=timeout,**self._abort_kwargs())
                else:
                    text=run([self.device.adb,'-s',self.device.serial,'shell',f"su -c '{cmd_line}'"],
                             timeout=timeout,**self._abort_kwargs())
            except RuntimeError as ex:
                if mode=='state' and str(ex).startswith('Command failed (6, 0x00000006):'):
                    raise ValueError('Native observation was incomplete; discard snapshot') from ex
                raise
        parsed=rows(text);proc=next((r for r in parsed if r.get('kind')=='process'),None)
        if not proc or not proc.get('start_ticks'):raise ValueError('Missing process generation')
        if self.process_start is None:self.process_start=proc['start_ticks']
        if proc['start_ticks']!=self.process_start:raise ValueError('Process generation changed')
        return dict(pid=int(self.pid),serial=self.device.serial,game_version=self.game_version,abi=getattr(self,'abi','x86_64'),
                    process_start=self.process_start,started_ns=started,ended_ns=fine_clock.now_ns(),rows=parsed)

    def _abort_kwargs(self):
        """The attach loop's stop check (Stop pressed, grace over), when it set one: helpers started through it can be
        killed while they run. Without one the calls are exactly what they were."""
        check=getattr(self,'abort_check',None)
        return {} if check is None else {'abort':check}

    def _stream(self):
        """The arm64 in-guest stream, opened lazily; None on Windows/x86_64 or while it is unavailable."""
        abi=getattr(self,'abi','x86_64')
        if abi!='arm64-v8a' or not getattr(self,'stream_verified',False):return None
        stream=getattr(self,'stream',None)
        if stream is not None and not stream.closed:return stream
        failed=getattr(self,'_stream_failed_at',None)
        if failed is not None and time.monotonic()-failed<ARM64_REOPEN_AFTER_S:return None
        if not stream_supported(self.device,abi):return None
        try:
            self.stream=InGuestStream(self.device.adb,self.device.serial,self.pid,build=getattr(self,'game_version',None))
        except Exception as ex:
            self.close_stream(failed=True,error=ex)
            return None
        return self.stream

    def close_stream(self,failed=False,error=None):
        stream=getattr(self,'stream',None)
        self.stream=None
        if failed:self._stream_failed_at=time.monotonic()
        if error is not None:self.stream_error=str(error) or type(error).__name__
        if stream is not None:stream.close()

    def preflight(self):
        """The lobby need not have kings, but its entire search must be healthy."""
        try:
            return self._preflight()
        except ValueError as ex:
            self._hint_on_mac(ex)
            raise

    def _preflight(self):
        scan=None
        for attempt in range(3):
            # The helper's own search stays capped at 12 s; the extra time covers starting adb and su and
            # getting the helper's summary back, so a slow search reports time_limit instead of being killed.
            try:
                scan=self.command('scan',deadline=time.monotonic()+12+PREFLIGHT_START_GRACE_S)
            except subprocess.TimeoutExpired as ex:
                raise ValueError('Observer search incomplete (scan: time_limit). No battle identity accepted. '
                                 'The search did not report back in time.'+self._slow_advice()) from ex
            try:
                verify_search(scan,'scan')
                break
            except ValueError as ex:
                if '(scan: time_limit)' in str(ex) and getattr(self,'last_scan_budget_ms',0)>=SLOW_EVIDENCE_S*1000:self.note_slow_scan()
                if '(scan: read_failed)' not in str(ex) or attempt>=2:
                    raise ValueError(str(ex)+search_progress(scan,'scan')+(slow_search_advice(ex) and self._slow_advice())) from ex
                time.sleep(0.25)
        summary=next(r for r in scan['rows'] if r.get('kind')=='search_summary')
        used,limit=summary.get('scanned_bytes'),summary.get('byte_limit')
        if type(used) is not int or type(limit) is not int or not 0<=used<=limit:
            raise ValueError('Observer search capacity could not be verified. No matchmaking started.')
        if limit-used<128*1024*1024:
            raise ValueError('Observer search is too close to its limit for another battle. Close and reopen Clash Royale, then check again. No matchmaking started.')
        return dict(complete=True,scanned_bytes=used,byte_limit=limit,headroom_bytes=limit-used,process_start=scan.get('process_start'))

    def _slow_advice(self):
        # The PC/MuMu advice: not on a Mac (arm64 guest), whose failures get the Screen vision hint instead.
        mac='arm64-v8a' in (getattr(self,'abi',None),getattr(getattr(self,'device',None),'_abi',None))
        return '' if mac else SLOW_SEARCH_ADVICE

    def discover(self,*,deadline=None):
        self.discovery_report={}
        scan=self.command('scan',deadline=deadline)
        self.discovery_report['scan']=scan
        try:
            verify_search(scan,'scan')
            self.note_scan_speed(scan)
        except ValueError as ex:
            # Only a search that had a real budget says the PC is slow; one a deadline cut short says nothing.
            if '(scan: time_limit)' in str(ex) and getattr(self,'last_scan_budget_ms',0)>=SLOW_EVIDENCE_S*1000:self.note_slow_scan()
            raise
        kings=[r for r in scan['rows'] if r.get('data_name_candidate') in KING_TOWERS and r.get('membership_matches')==1]
        if len(kings)!=2: raise ValueError(f'Expected exactly two current kings, saw {len(kings)}')
        combined=self.command('worldstate',kings[0]['address'],deadline=deadline)
        worlds,states=split_world_state(combined)
        self.discovery_report.update(world=worlds,state=states)
        verify_search(combined,'worldscan')
        ws=[r for r in worlds['rows'] if r.get('kind')=='world']
        if len(ws)!=1: raise ValueError(f'Ambiguous world: {len(ws)}')
        verify_search(combined,'statefind')
        ss=[r for r in states['rows'] if r.get('kind')=='state']
        if len(ss)!=1: raise ValueError(f'Ambiguous state manager: {len(ss)}')
        return dict(scan=scan,world=worlds,state=states,address=ss[0]['address'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',default='discover');p.add_argument('--address');p.add_argument('--out',type=Path,required=True)
    p.add_argument('--capture',action='store_true');p.add_argument('--seconds',type=int,default=0);a=p.parse_args()
    if not 0<=a.seconds<=300:raise ValueError('Maximum300seconds')
    r=Reader();r.verify_build();report=r.discover() if a.mode=='discover' else r.command(a.mode,a.address)
    a.out.parent.mkdir(parents=True,exist_ok=True)
    a.out.write_text(json.dumps(report,indent=2))
    if a.capture:r.device.capture(a.out.parent/(a.out.stem+'-screen.png'))
    print(json.dumps({k:v for k,v in report.items() if k not in ('rows','scan','world','state')},indent=2))
    if a.seconds:
        folder=a.out.parent/(a.out.stem+'-samples');folder.mkdir(exist_ok=False)
        address=report.get('address',a.address);end=time.monotonic()+a.seconds;n=0
        with (folder/'observations.jsonl').open('w') as log:
            while time.monotonic()<end and not (folder/'STOP').exists():
                snap=r.command('state',address);log.write(json.dumps(snap)+'\n');log.flush()
                w=next(s for s in snap['rows'] if s.get('kind')=='world');st=next(s for s in snap['rows'] if s.get('kind')=='state')
                if n%20==0:
                    r.device.capture(folder/f'frame-{n:04}.png')
                    print(json.dumps(dict(n=n,tick=st['tick'],elixir=w['elixir_raw_candidate'],hand=w.get('hand_slots'),evo=w.get('evolution_progress'),finalized=w['finalized_candidate'])),flush=True)
                n+=1
                if w['finalized_candidate']:break
                time.sleep(.2)


if __name__=='__main__':main()
