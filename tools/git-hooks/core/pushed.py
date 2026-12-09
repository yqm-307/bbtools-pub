"""What a push publishes and which review ticket covers it.

A ticket records the reviewed code commit X and lives in a later, ticket-only commit (a commit
cannot contain its own hash), so the ticket for the newest code commit is looked up in the pushed tip.
"""
import datetime
import json
import re
import sys
from runner import HookError, RuleFail, git

TICKETS = '.config/review-tickets/'
MERGE_REVIEW_GROUPS = ('unresolved_p1', 'explained_p1', 'notes')
OID = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')


def is_null(oid):
    return set(oid) == {'0'}


def empty_tree():
    return git('hash-object', '-t', 'tree', '/dev/null').stdout.strip()


def resolve(rev):
    return git('rev-parse', '--verify', '--end-of-options', f'{rev}^{{commit}}').stdout.strip()


def ancestor(base, tip):
    p = git('merge-base', '--is-ancestor', base, tip, check=False)
    if p.returncode not in (0, 1):
        raise HookError(p.stderr.strip() or 'cannot determine ancestry')
    return p.returncode == 0


def changed_paths(commit):
    p = git('rev-parse', '--verify', '--quiet', f'{commit}^1', check=False)
    parent = p.stdout.strip() if p.returncode == 0 else empty_tree()
    out = git('diff', '--name-only', '-z', '--no-renames', parent, commit, '--').stdout
    return [n for n in out.split('\0') if n]


def plan(ctx, update, remote=None):
    """tip, base and the newest commit that changed code (None when only tickets are pushed).

    `remote` is the tracking-ref source once it is verified to match the push target;
    new-branch commit exclusion must use the same identity as the ticket snapshot.
    """
    tip = resolve(update['oid'])
    if not is_null(update['old']):
        old = resolve(update['old'])
        commits = git('rev-list', f'{old}..{tip}').stdout.split()
        mb = git('merge-base', old, tip, check=False)
        base = mb.stdout.strip() if mb.returncode == 0 else empty_tree()
    else:
        args = ['rev-list', '--boundary', tip]
        if remote:
            args += ['--not', f'--remotes={remote}']
        lines = git(*args).stdout.split()
        commits = [x for x in lines if not x.startswith('-')]
        bounds = [x[1:] for x in lines if x.startswith('-')]
        if commits:
            base = bounds[0] if bounds else empty_tree()
        else:
            base = tip
    code = next((c for c in commits
                 if any(not n.startswith(TICKETS) for n in changed_paths(c))), None)
    return {'tip': tip, 'base': base, 'code': code, 'ref': update['remote_ref'], 'old': update['old']}


def push_target_remote(ctx):
    """跟踪引用的来源确认与本次推送地址一致才可用作已发布证据；fetchurl/pushurl
    分离、直推 URL 或地址无法确认时，不授予继承豁免，新分支也不按远端排除提交。

    pre-push 收到的是 insteadOf 展开后的实际推送地址（有 pushurl 时取 pushurl），
    `git remote get-url --push` 返回同一个展开结果，逐字节比较即可。
    """
    remote, url = ctx.get('remote'), ctx.get('remote_url')
    if not remote or not url:
        return None
    # ponytail: 多 pushurl 只取最后一条，多目的地镜像推送不授予豁免（fail-closed）
    resolved = git('remote', 'get-url', '--push', '--', remote, check=False)
    if resolved.returncode != 0 or resolved.stdout != url + '\n':
        return None
    return remote


def candidates(ctx):
    remote = push_target_remote(ctx)
    for update in ctx['updates']:
        if is_null(update['oid']):
            print(f'SKIP {update["remote_ref"]}: deletion has no candidate code', file=sys.stderr)
            continue
        yield {**plan(ctx, update, remote=remote), 'remote': remote, 'remote_url': ctx.get('remote_url')}


def published_ticket_blobs(info):
    """被推远端跟踪引用与推送目标的共同历史里已发布的票据：path -> 该路径出现过的 blob SHA 集合。

    快照取每条远端引用与 tip 的 merge-base，主线在功能分支合入后继续前进不影响继承判定；
    票据本是不可变记录，内容一致即视为已发布。criss-cross 多 merge-base 只取第一个。
    """
    remote = info.get('remote')
    if not remote:
        return {}
    refs = git('for-each-ref', '--format=%(refname)', f'refs/remotes/{remote}/').stdout.split()
    pattern = re.compile(re.escape(TICKETS) + r'\d{4}-\d{2}-\d{2}/(?:' + OID.pattern + r')\.json\Z')
    published = {}
    for ref in refs:
        mb = git('merge-base', ref, info['tip'], check=False)
        if mb.returncode != 0:
            if mb.returncode != 1:
                raise HookError(mb.stderr.strip() or 'cannot determine merge base')
            continue
        base_rev = mb.stdout.split('\n')[0].strip()
        rows = git('ls-tree', '-r', '-z', base_rev, '--', TICKETS.rstrip('/')).stdout.split('\0')
        for row in rows:
            if not row:
                continue
            meta, name = row.split('\t', 1)
            if meta.split()[1] == 'blob' and pattern.match(name):
                published.setdefault(name, set()).add(meta.split()[2])
    return published


def added_review_tickets(info):
    """与推送目标原有树比较。既有票据是合并依据，不允许原地替换、篡改或移走。

    共同历史中同路径同内容的票据视为已发布的继承票据：不校验、不作为本次代码的
    审查凭据；同路径内容不同视为篡改，祖先历史里的票据在 tip 消失视为删除。远端
    从未见过的票据才是本次新增，按其 commit 校验，同一 commit 的第二份票据不豁免。
    """
    previous = info['base'] if is_null(info['old']) else info['old']
    fields = git('diff', '--name-status', '-z', '--no-renames', previous, info['tip'],
                 '--', TICKETS.rstrip('/')).stdout.split('\0')[:-1]
    added = []
    for status, path in zip(fields[::2], fields[1::2], strict=True):
        match = re.fullmatch(re.escape(TICKETS) + r'\d{4}-\d{2}-\d{2}/(' + OID.pattern + r')\.json', path)
        if not match:
            continue
        if status != 'A':
            raise RuleFail('E-TICKET-PUBLISHED', [f'{info["ref"]}: 已发布票据不能修改、移动或删除：{path}'],
                           '保留历史清单；对新的代码提交另建票据。')
        added.append((path, match[1]))
    published = published_ticket_blobs(info)
    for path, versions in published.items():
        blob = git('rev-parse', '--verify', '--quiet', f'{info["tip"]}:{path}', check=False).stdout.strip()
        if not blob:
            raise RuleFail('E-TICKET-PUBLISHED', [f'{info["ref"]}: 已发布票据不能修改、移动或删除：{path}'],
                           '保留历史清单；对新的代码提交另建票据。')
        if len(versions) > 1:
            raise RuleFail('E-TICKET-PUBLISHED', [f'{info["ref"]}: 已发布票据存在冲突版本：{path}'],
                           '同一票据在共同历史里出现不同内容；先核对远端记录再推送。')
        if blob not in versions:
            raise RuleFail('E-TICKET-PUBLISHED', [f'{info["ref"]}: 已发布票据被篡改：{path}'],
                           '已发布内容不可变；对新的代码提交另建票据。')
    # 同一 commit 在 tip 有两份路径时，新增的副本不参与继承豁免：唯一性是票据的
    # 前提，重复票据必须进 load_ticket 报「有多份 ticket」，哪怕副本来自合并。
    rows = git('ls-tree', '-r', '-z', info['tip'], '--', TICKETS.rstrip('/')).stdout.split('\0')
    code_paths = {}
    for row in rows:
        if not row:
            continue
        name = row.split('\t', 1)[-1]
        commit = re.fullmatch(re.escape(TICKETS) + r'\d{4}-\d{2}-\d{2}/(' + OID.pattern + r')\.json', name)
        if commit:
            code_paths.setdefault(commit[1], []).append(name)
    duplicated = {code for _, code in added if len(code_paths.get(code, [])) > 1}
    return [code for path, code in added if path not in published or code in duplicated]


def review_ticket_targets(ctx):
    """两条旧凭证规则检查同一范围：本次代码的票据，以及首次补交的新格式票据。"""
    for info in candidates(ctx):
        codes = added_review_tickets(info)
        if info['code'] and info['code'] not in codes:
            codes.append(info['code'])
        for code in codes:
            yield {**info, 'code': code}


def ticket_path(tip, code):
    names = git('ls-tree', '-r', '--name-only', '-z', tip, '--', TICKETS.rstrip('/')).stdout.split('\0')
    return [n for n in names if re.fullmatch(re.escape(TICKETS) + r'\d{4}-\d{2}-\d{2}/' + code + r'\.json', n)]


def load_ticket(info):
    """Read the ticket for info['code']; a ticket whose result is not pass is not validated further."""
    code, tip = info['code'], info['tip']
    paths = ticket_path(tip, code)
    if not paths:
        raise RuleFail('E-TICKET-MISSING', [
            f'{info["ref"]}: 代码 commit {code} 没有 ticket（应在 {TICKETS}<YYYY-MM-DD>/{code}.json）'])
    if len(paths) > 1:
        raise RuleFail('E-TICKET-INVALID', [f'{code} 有多份 ticket：{", ".join(paths)}'])
    path = paths[0]
    try:
        ticket = json.loads(git('show', f'{tip}:{path}').stdout)
    except ValueError:
        raise RuleFail('E-TICKET-INVALID', [f'{path}: 不是合法 JSON']) from None
    if not isinstance(ticket, dict):
        raise RuleFail('E-TICKET-INVALID', [f'{path}: 顶层必须是 JSON 对象'])
    result = ticket.get('result')
    if result == 'pending':
        raise RuleFail('E-TICKET-PENDING', [f'{path}: result 仍是 pending，ticket 还是未填写的骨架'],
                       '完成审查后填写 result（pass/fail）、reviewer、summary 与各 check，再提交 ticket')
    if result == 'fail':
        raise RuleFail('E-TICKET-REVIEW-FAILED', [f'{path}: result 为 fail，审查未通过，不能 push'],
                       '先修复审查发现的问题，对新的代码 commit 重新审查并生成新的 ticket')
    if result != 'pass':
        raise RuleFail('E-TICKET-INVALID', [f'{path}: result 必须是 pass、fail 或 pending，实际为 {result!r}'])
    return path, ticket


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def validate(path, ticket, info):
    problems = []
    if ticket.get('schema_version') != 1:
        problems.append('schema_version 必须是 1')
    if ticket.get('commit') != info['code']:
        problems.append(f'commit 是 {ticket.get("commit")!r}，应为被审查的代码 commit {info["code"]}（amend/rebase 后需重新审查并生成）')
    elif not ancestor(info['code'], info['tip']):
        problems.append('票据所指代码提交不在本次推送目标的历史中')
    date = ticket.get('date')
    try:
        datetime.date.fromisoformat(date)
        if date != path.split('/')[-2]:
            problems.append(f'date {date} 与所在目录 {path.split("/")[-2]} 不一致')
    except (TypeError, ValueError):
        problems.append('date 必须是 YYYY-MM-DD')
    for field in ('reviewer', 'summary'):
        if not nonempty(ticket.get(field)):
            problems.append(f'{field} 必须是非空字符串')
    checks = ticket.get('checks')
    if not isinstance(checks, list):
        problems.append('checks 必须是数组')
        checks = []
    for i, check in enumerate(checks):
        name = check.get('id') if isinstance(check, dict) else None
        if not nonempty(name) or check.get('kind') not in ('auto', 'attested'):
            problems.append(f'checks[{i}] 需要 id 与 kind（auto 或 attested）')
        elif check.get('status') != 'pass':
            problems.append(f'检查项 {name} 未通过：status={check.get("status")!r}')
    if problems:
        raise RuleFail('E-TICKET-INVALID', [f'{path}: {x}' for x in problems])
    base = ticket.get('base')
    if not (isinstance(base, str) and OID.fullmatch(base)):
        raise RuleFail('E-TICKET-BASE', [f'{path}: base 必须是完整提交哈希'])
    base = resolve(base)
    if base == info['code'] or not ancestor(base, info['code']):
        raise RuleFail('E-TICKET-BASE', [f'{path}: base 必须是被审查 commit 的严格祖先，审查范围为 base..commit'])
