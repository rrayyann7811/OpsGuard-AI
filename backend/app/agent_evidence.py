"""Application-controlled collectors. No model-selected commands or host-wide Git discovery."""
import hashlib
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import time
from app.incidents import redact
from app.service_catalog import allowed_suffixes, approved_roots, checked_relative, checked_source, source_roots

MAX_SOURCE_FILES = 20
MAX_WINDOWS = 30
MAX_WINDOWS_PER_FILE = 7

# Frames are hints for matching files already discovered inside an approved root.
PYTHON_FRAME = re.compile(r'File "([^"]+)", line ([0-9]{1,9})\b')
JVM_FRAME = re.compile(r'at ([^\s(]+)\(([^():]+\.(?:java|kt)):([0-9]{1,9})\)')
DOTNET_FRAME = re.compile(r'(?:at .+? )?in (.+\.cs):line ([0-9]{1,9})\b')
DIRECT_FRAME = re.compile(
    r'(?:at (?:.*?\()?|from )?([^\s()]+\.[a-zA-Z0-9]+):([0-9]{1,9})(?::\d+)?(?:\)|\s|:|$)'
)


def stack_frames(trace):
    suffixes = allowed_suffixes()
    for raw in (trace or "").splitlines():
        frame = raw.strip()
        package = None
        if match := PYTHON_FRAME.match(frame):
            name, line = match.groups()
            if re.search(r"(?:^|/)(?:lib/python[0-9.]+|Lib)/", name):
                continue
        elif match := JVM_FRAME.match(frame):
            method, name, line = match.groups()
            if method.startswith(("java.", "javax.", "jdk.", "sun.", "kotlin.", "com.sun.")):
                continue
            package = method.split("/")[-1].rsplit(".", 2)[0].replace(".", "/")
        elif match := DOTNET_FRAME.match(frame):
            if frame.startswith(("at System.", "at Microsoft.")):
                continue
            name, line = match.groups()
        elif match := DIRECT_FRAME.match(frame):
            name, line = match.groups()
        else:
            continue
        try:
            path = checked_relative(name.replace("\\", "/"))
        except ValueError:
            continue
        if path.suffix == ".go" and path.as_posix().startswith((
            "runtime/", "net/http/", "go/src/", "$GOROOT/", "src/runtime/", "src/net/http/"
        )):
            continue
        if path.suffix in suffixes and int(line) > 0:
            yield path, int(line), package


def sanitize(text):
    text = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', lambda match:'[PRIVATE KEY REDACTED]'+'\n'*match.group(0).count('\n'), text, flags=re.S)
    text = re.sub(r'\bsk-[A-Za-z0-9_-]{16,}', '[API KEY REDACTED]', text)
    return redact(text)


def bounded_command(args, cwd, timeout=4, limit=65536):
    env = {'PATH':os.defpath, 'HOME':'/nonexistent', 'GIT_CONFIG_NOSYSTEM':'1',
           'GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_OPTIONAL_LOCKS':'0', 'LC_ALL':'C'}
    process = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, start_new_session=True)
    output = bytearray()
    errors = bytearray()
    deadline = time.monotonic()+timeout
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    try:
        while selector.get_map():
            if time.monotonic() > deadline: raise TimeoutError('Read-only command timed out')
            for key, _ in selector.select(.05):
                chunk = os.read(key.fileobj.fileno(), 4096)
                if not chunk: selector.unregister(key.fileobj); continue
                (output if key.data == "stdout" else errors).extend(chunk)
                if len(output)+len(errors) > limit: raise ValueError('Read-only command output limit exceeded')
        code = process.wait(timeout=max(.1, deadline-time.monotonic()))
        return code, sanitize(output.decode('utf-8',errors='replace'))
    finally:
        selector.close()
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGKILL)
        process.wait()
        process.stdout.close()
        process.stderr.close()


class RepositoryReader:
    def __init__(self, project_root):
        requested = Path(project_root).absolute()
        if requested.is_symlink() or requested.resolve() != requested:
            raise ValueError('Repository root must not traverse symbolic links')
        self.root = requested.resolve()
        if not self.root.is_dir(): raise ValueError('Invalid project root')

    def allowed(self, service):
        return approved_roots(service)

    def checked_location(self, path):
        current = self.root
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError('Symbolic links are not allowed')
        resolved = current.resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError('Source path escaped project root')
        return resolved

    def safe_file(self, relative, service):
        path = checked_source(relative, service)
        resolved = self.checked_location(path)
        if not resolved.is_file() or resolved.stat().st_size > 65536:
            raise ValueError('Source file outside bounds')
        return resolved

    def read(self, relative, service):
        self.safe_file(relative,service)
        # Walk from a directory descriptor so intermediate symlink swaps cannot escape.
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptor = None
        try:
            parts = Path(relative).parts
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > 65536:
                raise ValueError('Source descriptor is not a bounded regular file')
            raw = os.read(descriptor,65537)
            if len(raw)>65536: raise ValueError('Source size limit')
            return sanitize(raw.decode('utf-8')), hashlib.sha256(raw).hexdigest()
        finally:
            if descriptor is not None: os.close(descriptor)
            os.close(directory)

    def source_files(self, service, names):
        found = 0
        suffixes = allowed_suffixes()
        for root in self.allowed(service):
            directory = self.checked_location(root)
            if not directory.is_dir():
                continue
            for folder, dirs, files in os.walk(directory, followlinks=False):
                base = Path(folder).relative_to(self.root)
                keep = []
                for name in sorted(dirs):
                    try:
                        checked_relative(base / name)
                    except ValueError:
                        continue
                    if not (self.root / base / name).is_symlink():
                        keep.append(name)
                dirs[:] = keep
                for name in sorted(files):
                    path = base / name
                    if path.suffix not in suffixes or (found >= MAX_SOURCE_FILES and name not in names):
                        continue
                    try:
                        self.safe_file(path, service)
                    except (ValueError, OSError):
                        continue
                    found += 1
                    yield path

    def candidates(self, service, trace):
        frames = list(stack_frames(trace))
        names = {path.name for path, _, _ in frames}
        fallback, matches = [], {}
        for path in self.source_files(service, names):
            if len(fallback) < MAX_SOURCE_FILES:
                fallback.append(path)
            if path.name in names:
                matches.setdefault(path.name, []).append(path)
            if not names and len(fallback) == MAX_SOURCE_FILES:
                break

        # Resolve duplicate basenames by path or JVM package, never by scan order.
        selected = {}
        for hint, line, package in frames:
            choices = [path for path in matches.get(hint.name, [])
                       if path.parts[-len(hint.parts):] == hint.parts]
            if package and len(choices) > 1:
                qualified = Path(package) / hint
                choices = [p for p in choices if p.parts[-len(qualified.parts):] == qualified.parts]
            if len(choices) == 1:
                centers = selected.setdefault(choices[0], [])
                if line not in centers and len(centers) < MAX_WINDOWS_PER_FILE:
                    centers.append(line)
            if len(selected) == MAX_SOURCE_FILES:
                break
        for path in fallback:
            if len(selected) == MAX_SOURCE_FILES:
                break
            selected.setdefault(path, [])
        return selected

    def collect(self, service, incident):
        matched, fallback = [], []
        for path, frames in self.candidates(service, incident.get('stack_trace')).items():
            # candidates() puts all frame-bearing files before the fallback files.
            if not frames and len(matched) + len(fallback) >= MAX_WINDOWS:
                break
            relative = path.as_posix()
            try:
                text, digest = self.read(relative, service)
            except (OSError, UnicodeDecodeError):
                continue
            lines = text.splitlines()
            centers = [n for n in frames if n <= len(lines)]
            frame_count = len(centers)
            centers.append(1)
            for index, line in enumerate(lines, 1):
                if len(centers) >= min(MAX_WINDOWS_PER_FILE, frame_count + 5):
                    break
                if any(term and term in line for term in (incident.get('error_type'), incident.get('error_message'))):
                    centers.append(index)
            seen = set()
            for index, center in enumerate(centers[:MAX_WINDOWS_PER_FILE]):
                start, end = max(1, center-12), min(len(lines), center+18)
                if not lines or (start, end) in seen:
                    continue
                seen.add((start, end))
                if index >= frame_count and len(matched) + len(fallback) >= MAX_WINDOWS:
                    break
                results = matched if index < frame_count else fallback
                results.append({'kind':'source','path':relative,'start_line':start,'end_line':end,
                    'content':'\n'.join(lines[start-1:end]),'sha256':digest})
                if len(matched) == MAX_WINDOWS:
                    return matched
        return (matched + fallback)[:MAX_WINDOWS]

    def git(self, operation, paths, commit=None, line_range=None):
        if operation not in ('log','show','diff','blame','status'):
            raise ValueError('Git operation is not allowlisted')
        # Reject inherited parent repositories, gitdir redirects, hooks/config includes and alternates.
        gitdir = self.root/'.git'
        if not gitdir.is_dir() or gitdir.is_symlink(): raise ValueError('No project-scoped Git repository. Parent repository discovery is prohibited.')
        if any(path.is_symlink() for path in gitdir.rglob('*')): raise ValueError('Git metadata symlinks prohibited')
        config = (gitdir/'config').read_text() if (gitdir/'config').exists() else ''
        if len(config)>16384 or re.search(r'\[include|worktree\s*=|fsmonitor\s*=',config,re.I) or (gitdir/'commondir').exists() or (gitdir/'objects/info/alternates').exists():
            raise ValueError('Unsupported Git indirection/configuration')
        if not paths: raise ValueError('Git operations require explicit approved source paths')
        for path in paths:
            relative = checked_relative(path)
            service = next((name for name in source_roots.get()
                            if any(root in relative.parents for root in self.allowed(name))), None)
            if service is None:
                raise ValueError('Git path outside allowlisted service roots')
            self.safe_file(path, service)
        prefix = ['git','--no-pager','--literal-pathspecs','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','diff.external=','-c','log.showSignature=false','-c','core.pager=cat']
        code, top = bounded_command(prefix+['rev-parse','--show-toplevel'],self.root)
        if code or Path(top.strip()).resolve()!=self.root: raise ValueError('Unexpected Git root')
        if commit is not None and not re.fullmatch(r'[0-9a-f]{40}',commit): raise ValueError('Invalid commit hash')
        if operation=='status': args=['status','--porcelain=v1','--untracked-files=no']
        elif operation=='log': args=['log','-n','8','--format=%H%x1f%aI%x1f%an%x1f%s']
        elif operation=='show': args=['show','--no-ext-diff','--no-textconv','--format=fuller','--stat',commit]
        elif operation=='diff': args=['diff','--no-ext-diff','--no-textconv','--unified=3',commit+'^',commit]
        else:
            start,end = line_range
            if not 1<=start<=end<=start+40: raise ValueError('Invalid blame range')
            args=['blame','--line-porcelain','-L',f'{start},{end}']
        return bounded_command(prefix+args+['--',*paths],self.root)

    def collect_git(self, sources):
        paths = sorted({source['path'] for source in sources})[:12]
        evidence, limitations = [], []
        try:
            code,status = self.git('status',paths)
            if code: raise ValueError('Git status unavailable')
            evidence.append({'kind':'git','operation':'status','commit_sha':None,'content':status or 'No tracked changes within inspected paths.'})
            code,history = self.git('log',paths)
            if code or not history.strip(): raise ValueError('No useful commits for inspected source files')
            commits=[]
            for line in history.splitlines():
                parts=line.split('\x1f',3)
                if len(parts)==4 and re.fullmatch(r'[0-9a-f]{40}',parts[0]):
                    commits.append(parts[0])
                    evidence.append({'kind':'git','operation':'log','commit_sha':parts[0], 'date':parts[1],'author':parts[2], 'content':parts[3]})
            for sha in commits[:3]:
                for operation in ('show','diff'):
                    code,output = self.git(operation,paths,commit=sha)
                    if not code: evidence.append({'kind':'git','operation':operation,'commit_sha':sha,'content':output})
                    else: limitations.append(f'Git {operation} unavailable for one scoped commit (root commits may lack a parent).')
            for source in sources[:2]:
                code,output=self.git('blame',[source['path']],line_range=(source['start_line'],source['end_line']))
                if not code: evidence.append({'kind':'git','operation':'blame','commit_sha':None,'path':source['path'],'content':output})
        except (ValueError,OSError,TimeoutError):
            limitations.append('Project-scoped Git evidence unavailable or rejected. The inherited parent/home repository was not inspected.')
        return evidence,limitations
