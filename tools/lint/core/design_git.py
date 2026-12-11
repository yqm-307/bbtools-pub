"""Read-only Git evidence shared by design checks."""
from fnmatch import fnmatchcase
from functools import cached_property
import os
from pathlib import Path
import re
import subprocess

from cpp import EXTENSIONS


class HistoryUnavailable(Exception):
    """A Git input could not be read, not a failure in a rule using it."""


class History:
    def __init__(self, ctx):
        self.ctx = ctx
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        self.env.update(PATH='/usr/bin:/bin', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_LAZY_FETCH='1',
                        GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1',
                        GIT_CONFIG_COUNT='2', GIT_CONFIG_KEY_0='core.fsmonitor', GIT_CONFIG_VALUE_0='false',
                        GIT_CONFIG_KEY_1='core.hooksPath', GIT_CONFIG_VALUE_1=os.devnull)
        if Path(self.git('rev-parse', '--show-toplevel').strip()).resolve() != ctx.root:
            raise HistoryUnavailable('history checks require the Git root as --root')
        self.base = self.git('rev-parse', '--verify', '--end-of-options', (ctx.baseline or 'HEAD') + '^{commit}').strip()
        self.tip = self.git('rev-parse', '--verify', 'HEAD^{commit}').strip()

    def call(self, cmd, **kwargs):
        return subprocess.run(cmd, cwd=self.ctx.root, env=self.env, capture_output=True, text=True,
                              timeout=self.ctx.cfg['timeout_seconds'], **kwargs)

    def git(self, *args):
        try:
            proc = self.call(['/usr/bin/git', *args])
        except (subprocess.TimeoutExpired, UnicodeDecodeError) as error:
            raise HistoryUnavailable(str(error)) from error
        if proc.returncode:
            raise HistoryUnavailable(proc.stderr.strip() or f'git {args[0]}: exit {proc.returncode}')
        return proc.stdout

    def text(self, path):
        return self.git('show', f'{self.tip}:{path}')

    @cached_property
    def changed(self):
        paths = self.git('diff', '--name-only', '-z', '--diff-filter=ACM', '--no-renames', '--no-ext-diff',
                         '--no-textconv', self.base, self.tip, '--').split('\0')
        return [p for p in paths if Path(p).suffix in EXTENSIONS and not any(
            fnmatchcase(p, mask) for mask in self.ctx.cfg['scope']['exclude'])]

    def added(self, path):
        diff = self.git('diff', '-U0', '--inter-hunk-context=0', '--no-ext-diff', '--no-textconv', '--no-color',
                        '--no-renames', self.base, self.tip, '--', ':(literal)' + path)
        return [number for start, size in re.findall(r'^@@ -\S+ \+(\d+)(?:,(\d+))? @@', diff, re.M)
                for number in range(int(start), int(start) + int(size or 1))]

    def has_addition(self, commit, path, text):
        diff = self.git('show', '--format=', '--no-notes', '--no-ext-diff', '--no-textconv', '--no-color',
                        '--no-renames', '--unified=0', commit, '--', ':(literal)' + path)
        return any(re.sub(r'\s+', ' ', row[1:].strip()) == text for row in diff.splitlines()
                   if row.startswith('+') and not row.startswith('+++ '))

    def log(self, *paths):
        return [dict(commit=oid, subject=subject) for row in self.git(
            'log', '--no-show-signature', '--format=%H%x09%s', f'{self.base}..{self.tip}', '--',
            *(':(literal)' + path for path in paths)).splitlines() if '\t' in row
                for oid, subject in [row.split('\t', 1)]]
