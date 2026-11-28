"""6 可读性与局部实现（6.1–6.5）的冻结预期（T2，来源：映射 §1.6 五行 + §4.5）。

6.3 行内「candidate/CHAIN_PARTIAL」与 §0.3 人工上限、§2 分桶冲突，按上限冻结为
manual_pending（handoff 记录该冲突；改判只改本文件两处断言）。
"""
import unittest

from design_fixtures import DesignCase, DesignGitCase

BAD_61 = {'dup.cc': 'int f(int x) { if (x > 0) { x = 1; } else { x = 1; } return x; }\n'}
LEGAL_61 = {
    'diff.cc': 'int g(int x) { if (x > 0) { x = 1; } else { x = 2; } return x; }\n',
    'dup_bad.cc': BAD_61['dup.cc']}
MISSING_61 = {'macro_branch.cc': (
    '#define ASSIGN(v) { v = 1; }\n'
    'int h(int x) { if (x > 0) ASSIGN(x) else ASSIGN(x) return x; }  // 分支体被宏遮蔽\n')}

BAD_62 = {'big_fn.cc': (
    '#include <string>\n'
    'void db_insert(int code);\n'
    'void render(const std::string& label);\n'
    'int process(const char* raw) {\n'
    '  // 阶段一：解析协议\n'
    '  int code = raw[0] - \'0\';\n'
    '  // 阶段二：写库\n'
    '  db_insert(code);\n'
    '  // 阶段三：拼 UI 文案\n'
    '  std::string label = "code=" + std::to_string(code);\n'
    '  render(label);\n'
    '  return code;\n'
    '}\n')}
LEGAL_62 = {
    'state_table.cc': (
        '// 单一协议状态表：各分支为同一协议的状态迁移，拆开反而要跨文件追踪。\n'
        'int step(int state, int ev) {\n'
        '  switch (state) {\n'
        '    case 0: return ev == 1 ? 1 : 0;\n'
        '    case 1: return ev == 2 ? 2 : 1;\n'
        '    case 2: return ev == 3 ? 0 : 2;\n'
        '    default: return state;\n'
        '  }\n'
        '}\n'),
    'big_fn_bad.cc': BAD_62['big_fn.cc']}

BAD_63 = {'hops.cc': (
    'int step3() { return 42; }\n'
    'int step2() { return step3(); }\n'
    'int step1() { return step2(); }\n'
    'int entry() { return step1(); }  // 连续跳过多个纯转发层\n')}
LEGAL_63 = {
    'unit.cc': 'constexpr int ms_to_s(int ms) { return ms / 1000; }  // 封装单位转换\n',
    'hops_bad.cc': BAD_63['hops.cc']}
MISSING_63_CHAIN = {'broken.cc': (
    'struct Chain {\n  int (*step_)();  // 经函数指针转发，静态调用图不完整\n'
    '  int entry() { return step_(); }\n};\n')}
MISSING_63_DISPATCH = {'tmpl.cc': (
    'template <class S> int forward_all(S s) { return s(); }  // 模板转发\n')}

BAD_64 = {'a.h': '/* 数量。 */\nint limit{0};\n'}          # 6.4：中文释义，非逐字重复
VERBATIM_64 = {'v.h': '/* limit。 */\nint limit{0};\n'}  # 6.4：注释逐字重复标识符
ENGLISH_64 = {'e.h': '/* the count. */\nint limit{0};\n'}  # 6.4：英文释义，非逐字重复
COVERED_64 = {'covered.h': (
    '/**\n'
    ' * Owns the terminal state and closes it after all operations settle.\n'
    ' */\n'
    'class State {\n'
    'public:\n'
    '  void close() {\n'
    '    /* terminal is fully stopped. */\n'
    '    if (terminal) {}\n'
    '  }\n'
    'private:\n'
    '  /* terminal state */\n'
    '  bool terminal{false};\n'
    '};')}
FAR_64 = {'far.h': (   # 注释离使用点超过两行，类型也无接口注释 → 不产生覆盖证据
    'class Queue {\n'
    'public:\n'
    '  void push(int v) {\n'
    '    /* bookkeeping step */\n'
    '    counter = v;\n'
    '    counter += v;\n'
    '    if (terminal) {}\n'
    '  }\n'
    'private:\n'
    '  /* terminal state */\n'
    '  bool terminal{false};\n'
    '  int counter{0};\n'
    '};')}
LEGAL_64 = {
    'b.h': '/* 上限单位：秒；0 为哨兵值表示不启用。 */\nint limit2{0};\n',
    'a_bad.h': BAD_64['a.h']}
MISSING_64 = {'orphan.h': '/* 数量。 */\n\nvoid unrelated();\n'}  # 注释归属不可解析

# 6.4 语料真实误报形状（raw-before.json 241 候选取证；正文均非逐字标签，按 §6.4
# 「带数值、表达式或多分句/因果/锁/时间约束、分区标题的正文不按名称翻译上报」）：
FP64 = {
    'num.h': (
        '/* 多留 10 字节，否则前缀挤掉正文尾部。 */\n'
        'char padded[64];\n'),                              # DebugPrint buf：数值+因果
    'mention.h': (
        '/* 观测归类用的 kind。 */\n'
        'int kind{0};\n'),                                   # ICoObject kind：正文仅提及变量名
    'time.h': (
        '/* 仅在析构后使用。 */\n'
        'int after_use{0};\n'),                              # 时间/生命期约束
    'guard.h': (
        '/* 锁内不得阻塞。 */\n'
        'int holder{0};\n'),                                 # 锁内/锁外约束
    'expr.h': (
        '/* 除以 1000 换算秒。 */\n'
        'long scale{0};\n'),                                 # 数值表达式
    'section.h': (
        '/* 阶段一：解析协议。 */\n'
        'int step_code{0};\n'),                              # mem_check：分区标题
    'clauses.h': (
        '/* 缓冲给前缀留位置；否则挤掉尾部。 */\n'
        'char tail[64];\n'),                                 # 多分句因果（无数值/枚举词）
    'anchor_bad.h': '/* limit。 */\nint limit{0};\n',        # 逐字哨兵仍报
}
KNOWN64 = {
    'plain_cn.h': '/* 数量。 */\nint stock{0};\n',           # 短中文释义仍 unknown candidate
    'plain_en.h': '/* the count. */\nint tally{0};\n',       # 短英文释义仍 unknown candidate
    'anchor_bad.h': FP64['anchor_bad.h'],
}

# 6.2 语料真实误报形状（projected-before.json 215 人工包取证）：
PIPELINE62 = {
    'pipeline.cc': (
        'extern int snprintf(char*, unsigned long, const char*, const char*);\n'
        'extern int printf(const char*, const char*);\n'
        'extern int fflush(void*);\n'
        'extern void* stdout_ref();\n'
        '// 同一输出工作：格式化、写出、冲刷是一条流水线，不是独立职责（语料 VPrint）。\n'
        'void write_line(const char* fmt, const char* msg) {\n'
        '  char padded[128];\n'
        '  snprintf(padded, 128, fmt, msg);\n'
        '  printf("%s\\n", padded);\n'
        '  fflush(stdout_ref());\n'
        '}\n'
        'extern int memcmp(const void*, const void*, unsigned long);\n'
        'extern void record_step(int);\n'
        'void run_steps(const int* lhs, const int* rhs) {\n'
        '  // 嵌套 lambda 内的辅助调用不是外层职责（语料 _TrackWaiter）。\n'
        '  auto step = [lhs]() { record_step(*lhs); };\n'
        '  step();\n'
        '  int diff[1];\n'
        '  // 比较运算调用嵌在条件里，不是顶层操作。\n'
        '  if (memcmp(lhs, rhs, sizeof(int)) == 0) { diff[0] = 0; }\n'
        '}\n'),
    'mixed_bad.cc': (
        'extern void db_insert(int);\n'
        'extern void render(int);\n'
        'int process(const char* raw) {\n'
        '  int code = raw[0] - 48;\n'
        '  db_insert(code);\n'
        '  render(code);\n'
        '  return code;\n'
        '}\n'),
}

BAD_65 = {'q.cc': (
    '#include <deque>\n#include <utility>\n'
    'struct Rec { int id; };\n'
    'struct Q {\n'
    '  Rec peek() { auto r = std::move(items_.front()); items_.pop_front(); return r; }  // 消费\n'
    '  std::deque<Rec> items_;\n'
    '};\n')}
LEGAL_65 = {
    'q2.cc': ('#include <deque>\n'
              'struct Rec { int id; };\n'
              'struct Q2 {\n'
              '  size_t size() const { return items_.size(); }  // 非消费式查询\n'
              '  std::deque<Rec> items_;\n'
              '};\n'),
    'q_bad.cc': BAD_65['q.cc']}
FAKE_65 = {'q_fake.cc': (
    '#include <deque>\n#include <utility>\n'
    'struct Rec { int id; };\n'
    'struct QF {\n'
    '  Rec peek_v2() { auto r = std::move(items_.front()); items_.pop_front(); return r; }  // 只改名，仍消费\n'
    '  std::deque<Rec> items_;\n'
    '};\n')}
REAL_65 = {'q_real.cc': (
    '#include <deque>\n'
    'struct Rec { int id; };\n'
    'struct QR {\n'
    '  const Rec& front() const { return items_.front(); }  // 只读\n'
    '  Rec pop() { auto r = std::move(items_.front()); items_.pop_front(); return r; }  // 名副实的消费\n'
    '  std::deque<Rec> items_;\n'
    '};\n')}
MISSING_65 = {'q_decl.h': ('struct Rec;\nstruct QD {\n  Rec peek();  // 实现不可见\n};\n')}


class IdenticalBranches(DesignCase):
    """6.1：线索类——重复分支检查；诊断与自动修复分开。"""

    def test_bad_candidate_normalized_equal(self):
        p, rep, _ = self.one('6.1', BAD_61)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.1', 'candidate', 'bad/6.1')
        facts = self.expect_facts(self.one_finding(rep, '6.1', 'bad/6.1'), '6.1', 'bad/6.1')
        self.assertTrue(facts['normalized_equal'], '两支规范化等价（§6.1）')
        self.assertFalse(facts['condition_side_effect'], '条件无副作用')

    def test_differing_branches_not_reported(self):
        p, rep, _ = self.one('6.1', LEGAL_61)
        self.assertEqual([r['file'] for r in self.findings_for(rep, '6.1')],
                         ['dup_bad.cc'], '只有哨兵被报')

    def test_macro_branch_uncovered(self):
        p, rep, _ = self.one('6.1', MISSING_61)
        self.assertEqual(p.returncode, 2)
        self.expect_status(rep, '6.1', 'uncovered', 'BRANCH_UNRESOLVED/6.1')
        self.expect_missing_code(rep, '6.1', 'BRANCH_UNRESOLVED', 'BRANCH_UNRESOLVED/6.1')


class LongFunctionMixedReasons(DesignGitCase):
    """6.2：人工类——行数仅定位，不按固定阈值拆函数。"""

    BIG_V1 = ('int process(const char* raw) {\n'
              '  int code = raw[0] - \'0\';\n'
              '  return code;\n'
              '}\n')

    def test_bad_manual_pending_intent_unknown(self):
        """无历史/契约锚点 → manual_pending/INTENT_UNKNOWN（§6.2）。"""
        p, rep, _ = self.one('6.2', BAD_62, manual=True)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.2', 'manual_pending', 'bad/6.2')
        facts = self.expect_facts(self.one_finding(rep, '6.2', 'bad/6.2'), '6.2', 'bad/6.2')
        self.assertTrue(facts['responsibility_candidates'], '职责候选事实（§6.2）')
        self.expect_manual_pending(rep, '6.2', 'bad/6.2')
        self.expect_missing_code(rep, '6.2', 'INTENT_UNKNOWN', 'bad/6.2')

    def test_anchored_by_history_still_manual(self):
        """有变更历史锚点（同一函数两轮不同原因修改）→ change_reasons 非空，
        判定仍为 manual_pending（人工上限，不因有历史而升级）。"""
        self.put_repo_tree({'src/big.cc': self.BIG_V1})
        self.put_repo_config(manual=('6.2',))
        self.git('add', '.')
        self.git('commit', '-qm', 'parse only')
        base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.put_repo_tree({'src/big.cc': BAD_62['big_fn.cc']})
        self.git('add', '.')
        self.git('commit', '-qm', 'add db write and ui label')
        p, rep = self.design_report(ctx='anchored/6.2', keys=('6.2',), baseline=base)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.2', 'manual_pending', 'anchored/6.2')
        facts = self.expect_facts(self.one_finding(rep, '6.2', 'anchored/6.2'), '6.2',
                                  'anchored/6.2')
        self.assertTrue(facts['change_reasons'], '历史锚点给出变化原因事实')

    def test_single_protocol_table_not_reported(self):
        """§6.2 例外：单一协议长状态表无职责候选；哨兵仍出包。"""
        p, rep, _ = self.one('6.2', LEGAL_62, manual=True)
        self.expect_status(rep, '6.2', 'manual_pending', 'legal/6.2')
        rows = self.findings_for(rep, '6.2')
        self.assertTrue(rows, '哨兵仍出包')
        self.assertFalse(any(f['file'] == 'state_table.cc' for f in rows),
                         '状态表不产生职责候选')

    def test_pipeline_lambda_and_comparison_no_pack(self):
        """§6.2 语料反例：同一输出工作（snprintf/printf/fflush）、嵌套 lambda 内的
        辅助调用与比较运算不构成独立职责；既有 BAD 形状的两个独立动作仍出包。"""
        p, rep, _ = self.one('6.2', PIPELINE62, manual=True)
        self.assertEqual(p.returncode, 0)
        rows = self.findings_for(rep, '6.2')
        self.assertEqual([r['file'] for r in rows], ['mixed_bad.cc'],
                         '既有两个独立动作的哨兵仍出包')
        self.assertFalse(any(r['file'] == 'pipeline.cc' for r in rows),
                         '输出流水线/嵌套 lambda 辅助/比较运算不产生包')


class OverFragmentedReading(DesignCase):
    """6.3：人工类——按 §0.3 上限冻结 manual_pending（行内冲突见文件头）。"""

    def test_bad_manual_pending_chain_facts(self):
        p, rep, _ = self.one('6.3', BAD_63, manual=True)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.3', 'manual_pending', 'bad/6.3')
        facts = self.expect_facts(self.one_finding(rep, '6.3', 'bad/6.3'), '6.3', 'bad/6.3')
        self.assertGreaterEqual(facts['hop_count'], 3, '往返跳数（§6.3）')
        self.assertTrue(facts['forward_only'], '纯转发层列表')
        self.assertIsNone(facts['real_call_example'], '无真实调用样例')
        self.expect_manual_pending(rep, '6.3', 'bad/6.3')

    def test_unit_conversion_helper_not_reported(self):
        """§6.3 例外：封装单位转换的辅助不报；哨兵仍出包。"""
        p, rep, _ = self.one('6.3', LEGAL_63, manual=True)
        self.expect_status(rep, '6.3', 'manual_pending', 'legal/6.3')
        rows = self.findings_for(rep, '6.3')
        self.assertTrue(rows, '哨兵仍出包')
        self.assertFalse(any(f['file'] == 'unit.cc' for f in rows),
                         '单位转换辅助不产生候选')

    def test_chain_partial_manual_pending(self):
        """行内 candidate/CHAIN_PARTIAL 按人工上限冻结为 manual_pending。"""
        p, rep, _ = self.one('6.3', MISSING_63_CHAIN, manual=True)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.3', 'manual_pending', 'CHAIN_PARTIAL/6.3')
        self.expect_missing_code(rep, '6.3', 'CHAIN_PARTIAL', 'CHAIN_PARTIAL/6.3')

    def test_template_dispatch_uncovered(self):
        """裸码 DISPATCH_UNRESOLVED 定型为 uncovered（同 1.3，见 design_fixtures 规则）。"""
        p, rep, _ = self.one('6.3', MISSING_63_DISPATCH, manual=True)
        self.assertEqual(p.returncode, 2)
        self.expect_status(rep, '6.3', 'uncovered', 'DISPATCH/6.3')
        self.expect_missing_code(rep, '6.3', 'DISPATCH_UNRESOLVED', 'DISPATCH/6.3')


class CommentRestatesCode(DesignCase):
    """6.4：线索类——T202 只判逐字重复，不猜中英文释义。"""

    def test_paraphrase_comment_keeps_restates_unknown(self):
        """中文释义（非逐字）不产生 restates_name 判决（§6.4 词法线索）。"""
        p, rep, _ = self.one('6.4', BAD_64)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.4', 'candidate', 'bad/6.4')
        facts = self.expect_facts(self.one_finding(rep, '6.4', 'bad/6.4'), '6.4', 'bad/6.4')
        self.assertTrue(facts['t202_candidate'], 'T202 形状事实（§6.4）')
        self.assertIsNone(facts['restates_name'], '无逐字重复 → 释义未知，不伪造语义')
        self.assertEqual(facts['extra_info'], [], '无单位/生命周期/哨兵信息')

    def test_verbatim_comment_restates_name(self):
        """逐字重复标识符是可机读词法线索 → restates_name=true。"""
        p, rep, _ = self.one('6.4', VERBATIM_64)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.4', 'candidate', 'verbatim/6.4')
        facts = self.expect_facts(self.one_finding(rep, '6.4', 'verbatim/6.4'), '6.4', 'verbatim/6.4')
        self.assertTrue(facts['t202_candidate'], 'T202 形状事实（§6.4）')
        self.assertTrue(facts['restates_name'], '注释逐字重复变量名')
        self.assertEqual(facts['extra_info'], [], '无单位/生命周期/哨兵信息')

    def test_english_paraphrase_keeps_restates_unknown(self):
        """英文释义同样不猜词义 → restates_name=null（与中文口径一致）。"""
        p, rep, _ = self.one('6.4', ENGLISH_64)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.4', 'candidate', 'english/6.4')
        facts = self.expect_facts(self.one_finding(rep, '6.4', 'english/6.4'), '6.4', 'english/6.4')
        self.assertTrue(facts['t202_candidate'], 'T202 形状事实（§6.4）')
        self.assertIsNone(facts['restates_name'], '无逐字重复 → 释义未知，不伪造语义')
        self.assertEqual(facts['extra_info'], [], '无单位/生命周期/哨兵信息')

    def test_meaningful_short_comment_not_reported(self):
        """§6.4 例外：解释单位/哨兵值的短注释不报；哨兵仍报。"""
        p, rep, _ = self.one('6.4', LEGAL_64)
        self.assertEqual([r['file'] for r in self.findings_for(rep, '6.4')],
                         ['a_bad.h'], '只有哨兵被报')

    def test_orphan_comment_uncovered(self):
        p, rep, _ = self.one('6.4', MISSING_64)
        self.assertEqual(p.returncode, 2)
        self.expect_status(rep, '6.4', 'uncovered', 'COMMENT_UNRESOLVED/6.4')
        self.expect_missing_code(rep, '6.4', 'COMMENT_UNRESOLVED', 'COMMENT_UNRESOLVED/6.4')

    def test_short_paraphrase_stays_unknown_candidate(self):
        """短中/英文释义仍出候选且 restates_name=null（不猜语义），逐字哨兵同树仍 true。"""
        p, rep, _ = self.one('6.4', KNOWN64)
        self.assertEqual(p.returncode, 0)
        rows = self.findings_for(rep, '6.4')
        self.assertEqual([r['file'] for r in rows],
                         ['anchor_bad.h', 'plain_cn.h', 'plain_en.h'], '三包各一条，不缺不漏')
        by_file = {r['file']: r for r in rows}
        self.assertIsNone(by_file['plain_cn.h']['facts']['restates_name'],
                          '中文释义 → unknown（null），不伪造语义')
        self.assertIsNone(by_file['plain_en.h']['facts']['restates_name'],
                          '英文释义 → unknown（null），与中文口径一致')
        self.assertTrue(by_file['anchor_bad.h']['facts']['restates_name'], '逐字哨兵仍 true')

    def test_corpus_false_positive_shapes_not_reported(self):
        """§6.4 语料误报形状（数值/表达式/因果/锁或时间约束、正文仅提及变量名、
        分区标题）不按名称翻译上报；逐字哨兵在同树仍出包。"""
        p, rep, _ = self.one('6.4', FP64)
        self.assertEqual(p.returncode, 0)
        rows = self.findings_for(rep, '6.4')
        self.assertTrue(rows, '逐字哨兵仍出包（不是漏扫）')
        exempt = sorted(f for f in FP64 if f != 'anchor_bad.h')
        offenders = sorted(f['file'] for f in rows if f['file'] in exempt)
        self.assertFalse(offenders,
                         f'语料误报形状不得归为复述候选（§6.4）: {offenders}')

    def test_interface_and_use_site_comments_cover_member(self):
        """接口和使用点已有说明时，报告覆盖证据并保持人工候选级别。"""
        p, rep, _ = self.one('6.4', COVERED_64)
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'covered/6.4')
        facts = self.expect_facts(row, '6.4', 'covered/6.4')
        coverage = facts['documentation_coverage']
        self.assertTrue(coverage, '应记录外围说明作为覆盖证据')
        self.assertIn('interface', {item['kind'] for item in coverage})
        self.assertIn('use-site', {item['kind'] for item in coverage})
        lines = [item['line'] for item in coverage]
        self.assertEqual(len(lines), len(set(lines)), f'同一注释不得重复出证: {coverage}')
        use_sites = [item for item in coverage if item['kind'] == 'use-site']
        self.assertTrue(all(item['use_lines'] for item in use_sites), '使用点须带使用行')
        self.assertEqual(row['status'], 'candidate', '覆盖证据只提示人工复核')

    def test_missing_ast_keeps_candidate_but_marks_incomplete(self):
        p, rep, _ = self.one('6.4', VERBATIM_64, extra='cdb = "absent.json"')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.expect_status(rep, '6.4', 'candidate', 'no AST')
        row = self.one_finding(rep, '6.4', 'no AST')
        self.assertEqual(row['status'], 'candidate')
        self.assertEqual(row['facts']['documentation_coverage'], [])
        assert rep is not None
        self.assertFalse(rep['coverage']['complete'])
        self.expect_missing_code(rep, '6.4', 'NO_AST', 'no AST')

    def test_same_line_shadow_does_not_replace_candidate_declaration(self):
        p, rep, _ = self.one('6.4', {'shadow.cc': (
            '/* value */\n'
            'int value = [] { int value = 1; return value; }();\n'
            'int read() {\n'
            '  // Read the published value.\n'
            '  return value;\n'
            '}\n')})
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'shadow')
        self.assertEqual(row['facts']['documentation_coverage'], [dict(
            kind='use-site', owner='read', line=4, quote='// Read the published value.', use_lines=[5])])

    def test_use_site_stays_in_innermost_callable(self):
        p, rep, _ = self.one('6.4', {'lambda.cc': (
            '/* terminal */\n'
            'int terminal;\n'
            'int read() {\n'
            '  /* outer only */ auto f = [] { /* lambda only */\n'
            '    return terminal; };\n'
            '  return terminal;\n'
            '}\n')})
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'lambda')
        sites = row['facts']['documentation_coverage']
        self.assertCountEqual([(s['quote'], s['owner'], s['use_lines']) for s in sites], [
            ('/* lambda only */', '<lambda>', [5]), ('/* outer only */', 'read', [6])])

    def test_trailing_comment_is_not_next_type_documentation(self):
        p, rep, _ = self.one('6.4', {'trailing.cc': (
            'int other; // units of other\n'
            'struct State {\n'
            '  /* terminal */\n'
            '  int terminal;\n'
            '};\n')})
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'trailing')
        self.assertEqual(row['facts']['documentation_coverage'], [])

    def test_type_sharing_line_with_earlier_declaration_does_not_inherit_comment(self):
        """上一行注释只属于该行首个声明；同行后续类型不能借用。"""
        p, rep, _ = self.one('6.4', {'shared.cc': (
            '/** Documents First only. */\n'
            'struct First {}; struct Second {\n'
            '  /* terminal */\n'
            '  int terminal;\n'
            '};\n')})
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'shared')
        self.assertEqual(row['facts']['documentation_coverage'], [],
                         '同行前一类型之后的声明不能继承上一行注释')

    def test_distant_comment_is_not_coverage(self):
        """离使用点超过两行、且类型无接口注释时，不给覆盖证据，命中不变。"""
        p, rep, _ = self.one('6.4', FAR_64)
        self.assertEqual(p.returncode, 0, p.stderr)
        row = self.one_finding(rep, '6.4', 'far/6.4')
        facts = self.expect_facts(row, '6.4', 'far/6.4')
        self.assertEqual(facts['documentation_coverage'], [], '远距离注释不是覆盖证据')
        self.assertEqual(row['status'], 'candidate', '无覆盖证据仍是候选')

    def test_multiline_use_line_is_the_identifier_line(self):
        """多行访问的注释距离按标识符所在行计：接收对象上方的远注释不是覆盖证据，
        紧邻成员名一行的注释是（以成员名行为使用行）；限定名跨行同理。"""
        p, rep, _ = self.one('6.4', {'both.cc': (
            'struct Queue {\n'
            '  /* terminal */\n'
            '  bool terminal{false};\n'
            '};\n'
            'Queue get(int);\n'
            'namespace ns {\n'
            '/* terminal */\n'
            'int terminal{0};\n'
            '}\n'
            'bool read() {\n'
            '  // Select the queue 🍏.\n'
            '  return get(\n'
            '      1\n'
            '      )\n'
            '  // Apply the terminal.\n'
            '      .terminal;\n'
            '}\n'
            'int read2() {\n'
            '  int spare = 0;\n'
            '  // Use the spare counter.\n'
            '  return ns::\n'
            '      terminal + spare;\n'
            '}\n')})
        self.assertEqual(p.returncode, 0, p.stderr)
        rows_list = self.findings_for(rep, '6.4')
        self.assertEqual(len(rows_list), 2, '两个逐字注释各出一条 finding')
        rows = {row['line']: row for row in rows_list}
        self.assertEqual(sorted(rows), [2, 7], 'finding 行对应两条逐字注释')
        member, declref = rows[2], rows[7]
        self.assertEqual(member['severity'], 'warn', '首版只报告（§4.3）')
        self.assertEqual(member['status'], 'candidate', '覆盖证据只提示人工复核')
        self.assertEqual(member['facts']['documentation_coverage'], [dict(
            kind='use-site', owner='read', line=15,
            quote='// Apply the terminal.', use_lines=[16])],
            '接收对象上方的注释距成员名超两行不得出证；成员名上一行的注释以成员名行为使用行')
        self.assertEqual(declref['severity'], 'warn', '首版只报告（§4.3）')
        self.assertEqual(declref['status'], 'candidate', '覆盖证据只提示人工复核')
        self.assertEqual(declref['facts']['documentation_coverage'], [dict(
            kind='use-site', owner='read2', line=20,
            quote='// Use the spare counter.', use_lines=[22])],
            '限定名跨行时使用行是标识符所在行，不是限定符所在行')


class NameHidesSideEffect(DesignCase):
    """6.5：行为类——按 API 契约写调用前后断言，不靠动词表。"""

    def test_bad_candidate_consume_under_peek(self):
        p, rep, _ = self.one('6.5', BAD_65)
        self.assertEqual(p.returncode, 0)
        self.expect_status(rep, '6.5', 'candidate', 'bad/6.5')
        facts = self.expect_facts(self.one_finding(rep, '6.5', 'bad/6.5'), '6.5', 'bad/6.5')
        self.assertTrue(facts['side_effects'], '副作用事实（§6.5）')
        self.assertIsNone(facts['contract_ref'], '无 API 契约声明')
        self.expect_missing_code(rep, '6.5', 'NO_BEHAVIOR_HARNESS', 'bad/6.5')
        self.expect_missing_code(rep, '6.5', 'NO_CONTRACT', 'bad/6.5')

    def test_nonconsuming_query_not_reported(self):
        """§6.5 例外：非消费式查询不报；哨兵仍报。"""
        p, rep, _ = self.one('6.5', LEGAL_65)
        self.assertEqual([r['file'] for r in self.findings_for(rep, '6.5')],
                         ['q_bad.cc'], '只有哨兵被报')

    def test_rename_still_consumes_still_reports(self):
        """假修：peek 改名 peek_v2 仍消费 → 仍报同一根因（名字不是证据）。"""
        p, rep, _ = self.one('6.5', FAKE_65)
        self.expect_status(rep, '6.5', 'candidate', 'fake/6.5')
        facts = self.expect_facts(self.one_finding(rep, '6.5', 'fake/6.5'), '6.5', 'fake/6.5')
        self.assertTrue(facts['side_effects'], '消费副作用仍在')

    def test_real_fix_not_reported(self):
        p, rep, _ = self.one('6.5', REAL_65)
        self.expect_status(rep, '6.5', 'not_reported', 'real/6.5')
        self.assertGreaterEqual(rep['coverage']['files_scanned'], 1)

    def test_body_unknown_uncovered(self):
        p, rep, _ = self.one('6.5', MISSING_65)
        self.assertEqual(p.returncode, 2)
        self.expect_status(rep, '6.5', 'uncovered', 'BODY_UNKNOWN/6.5')
        self.expect_missing_code(rep, '6.5', 'BODY_UNKNOWN', 'BODY_UNKNOWN/6.5')


if __name__ == '__main__':
    unittest.main()
