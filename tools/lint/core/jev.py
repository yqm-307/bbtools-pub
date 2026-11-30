"""Jev（TypeSafe System One 决策模型）调用，只供 kind = "jev" 的规则使用。

请求经本机 `jev` CLI（`jev ask`，JSON 进出）发出：密钥与网关由 CLI 自己管，本仓不读写凭据。
答复只用 choice/score/noul 的概率，不产出正文；不可用、超时、答复不合法一律抛 JevError，
由规则记成不阻塞的 error。可传 audit 路径，每次调用追加一行 JSON（请求哈希、模型、答案、
耗时、错误），供改问法或 Jev 升级后回放阈值；审计写失败不影响判定。
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
import time

_AUDIT_LOCK = threading.Lock()


class JevError(Exception):
    """Jev 未给出可用答复；调用方记成 error，不当作通过或命中。"""


def ask(state, questions, timeout, audit=None, tag=''):
    """一次 System One 请求；返回 {问题 id: 答复}，缺任何一个问题的答复都算失败。"""
    request = json.dumps({'state': state, 'questions': questions}, ensure_ascii=False, sort_keys=True)
    started = time.monotonic()
    reply, error = {}, None
    exe = shutil.which('jev')
    try:
        if exe is None:
            raise JevError('jev CLI not found on PATH')
        p = subprocess.run([exe, 'ask', '--timeout', str(timeout)], input=request,
                           capture_output=True, text=True, timeout=timeout + 5)
        try:
            reply = json.loads(p.stdout)
        except ValueError:
            raise JevError(f'unreadable reply (exit {p.returncode})') from None
        answers = reply.get('answers') if isinstance(reply, dict) else None
        if not isinstance(answers, dict) or set(questions) - set(answers):
            detail = reply.get('error') if isinstance(reply, dict) else None
            raise JevError(str(detail or 'reply misses answers'))
        return answers
    except subprocess.TimeoutExpired:
        error = 'timeout'
        raise JevError(error) from None
    except (JevError, OSError) as exc:
        error = str(exc)
        raise JevError(error) from None
    finally:
        if audit:
            _audit(audit, tag, request, reply, error, started)


def _audit(path, tag, request, reply, error, started):
    reply = reply if isinstance(reply, dict) else {}
    row = {'ts': round(time.time(), 3), 'tag': tag,
           'request_sha256': hashlib.sha256(request.encode()).hexdigest(),
           'model': reply.get('jev_model'), 'input_tokens': reply.get('input_tokens'),
           'answers': reply.get('answers'),
           'ms': int((time.monotonic() - started) * 1000), 'error': error}
    try:
        with _AUDIT_LOCK:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
    except OSError:
        pass
