#!/usr/bin/env python3
"""只读 C++ 全量候选扫描；告警不是缺陷或语义验证结论。"""
import argparse
from functools import partial
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent / 'core'))
from configuration import CONFIG, load_config
from cpp import EXTENSIONS
from scan import Scan


def toolkit_scan(engine, root, cfg, rules):
    from configuration import rule_options
    from cpp import Source
    from registry import load_check, load_meta
    checks = []
    for rule in dict.fromkeys(['T000', *rules]):
        meta = load_meta(rule)
        if meta['interface'] != 'cpp':
            raise ValueError(f'{rule}: this entry requires C++ source rules, not Git evidence checks')
        checks.append((rule, load_check(rule), rule_options(cfg, rule, meta), meta.get('report_class', 'candidate')))
    return engine(root, cfg, checks, Source, classified_report=True,
                  lexical_error=lambda source: source.has_lexical_error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--toolkit-root', type=Path, help='使用指定可信 toolkit 中的扫描与测量引擎')
    parser.add_argument('--root', type=Path, required=True, help='源码目录；输出与排除路径相对于它')
    parser.add_argument('--config', type=Path, help='统一 TOML 配置；缺省向上查找 .config/lint.toml')
    parser.add_argument('--format', choices=('text', 'json', 'diagnostic'),
                        help='设计检查默认 diagnostic（带源码），普通扫描默认 text；json 供程序读取')
    parser.add_argument('--design', action='store_true', help='运行只报告的设计检查')
    parser.add_argument('--review-evidence', action='store_true',
                        help='为推送评审保留词法覆盖缺口，输入和词法错误仍失败')
    parser.add_argument('--lang', choices=('en', 'zh'), help='设计检查报告的语言；默认 en，中文用 zh')
    parser.add_argument('--check', action='append', default=[], help='只列指定设计检查，可重复')
    parser.add_argument('--baseline', help='设计历史检查的 Git 基准')
    args = parser.parse_args()
    if args.format is None:
        args.format = 'diagnostic' if args.design else 'text'
    if args.format == 'diagnostic' and not args.design:
        parser.error('--format diagnostic requires --design')
    if not args.design and (args.check or args.baseline):
        parser.error('--check and --baseline require --design')
    if not args.design and args.lang:
        parser.error('--lang requires --design')
    if args.review_evidence and (args.design or args.format != 'json'):
        parser.error('--review-evidence requires a lexical scan with --format json')
    try:
        root = args.root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError('root must be a directory')
        path = args.config or next((p / CONFIG for p in (root, *root.parents)
                                    if (p / CONFIG).is_file()), None)
        core = args.toolkit_root.resolve() / 'tools/lint/core' if args.toolkit_root is not None else None
        make_scan = Scan
        if core is not None:
            make_scan = partial(toolkit_scan, runpy.run_path(str(core / 'source_scan.py'))['Scan'])
        if args.design:
            from design import run
            if core is None:
                return run(root, path, args)
            measure = SimpleNamespace(**runpy.run_path(str(core / 'design_measure.py')))
            preset = Path(__file__).resolve().parent.parent / 'complexity/config.example.toml'
            return run(root, path, args, make_scan=make_scan, measure=measure, complexity_preset=preset)
        cfg = load_config(path)
        scan = make_scan(root, cfg, cfg['scan']['rules'])
        for file in sorted(root.rglob('*')):
            if file.suffix in EXTENSIONS and (file.is_file() or file.is_symlink()):
                scan.file(file)
        if not scan.files:
            scan.emit('.', 1, 'T000', 'incomplete: no source files scanned')
        report = scan.report()
        if args.format == 'json':
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            for row in report['findings']:
                print(f'{row["file"]}:{row["line"]} {row["rule"]} warn {row["message"]}')
        summary = report['summary']
        print(f'lexical scan: files={scan.files}, partial={len(scan.partial)}, '
              f'warnings={summary["findings"]}, '
              f'candidates={summary["candidate_findings"]}, '
              f'coverage_gaps={summary["coverage_findings"]}, '
              f'excluded={len(scan.excluded)}; no semantic pass claimed', file=sys.stderr)
        if args.review_evidence:
            return 2 if scan.failed_inputs or not scan.files else 0
        return 2 if scan.partial else 0
    except (OSError, ValueError) as error:
        print(f'.:1 T000 warn incomplete: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
