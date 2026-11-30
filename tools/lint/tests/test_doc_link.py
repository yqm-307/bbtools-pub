"""Real Git regression for doc-link：启发式文件引用识别工具（warn/notice 级）。

doc-link 固定 warn/notice（参照 header-implementation）：发现候选时输出 WARN 但提交仍
放行（exit 0），不阻断；无候选时 PASS。检测能力由 WARN 输出 + 历史证明脚本验证。白名单：
行内 doc-link:allow（行级）与 scope.exclude（文件级）。每个用例在自有临时仓跑真实 git
commit，hooks 经 core.hooksPath 接线；不碰真实 checkout 或 remote。
"""
import os
import unittest

from _support import GitCase, config_text


class DocLinkCase(GitCase):
    def setUp(self):
        super().setUp()
        self.git('config', 'core.hooksPath', str(self.tools / 'git-hooks' / 'hooks'))
        self.put('.config/lint.toml', config_text(scan=(), commit=('doc-link',), push=()), root=self.repo)
        self.put('docs/target.md', '# Title\n\n## 2. 协程注册与调用语法\n\nbody\n', root=self.repo)
        self.put('docs/index.md', '# Index\n\n[ok](target.md)\n', root=self.repo)
        self.git('add', '.')
        self.git('commit', '-qm', 'seed docs + config')
        self.head_before = self.git('rev-parse', 'HEAD').stdout.strip()

    def commit(self, message='change', ok=True):
        p = self.run_cmd('git', 'commit', '-qm', message, cwd=self.repo)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def set_index(self, text):
        self.put('docs/index.md', text, root=self.repo)
        self.git('add', 'docs/index.md')

    def assert_warns(self, p, needle):
        self.assertEqual(p.returncode, 0, p.stderr)          # warn 不阻断
        self.assertIn('WARN doc-link', p.stderr)
        self.assertIn('E-DOC-LINK', p.stderr)
        self.assertIn(needle, p.stderr)
        self.assertNotIn('PASS doc-link', p.stderr)

    # --- 检测能力（warn 候选）---

    def test_broken_relative_link_warns(self):
        self.set_index('# Index\n\n[bad](missing.md)\n')
        p = self.commit('broken link')
        self.assert_warns(p, 'missing.md')

    def test_valid_relative_link_passes(self):
        self.set_index('# Index\n\n[ok](target.md) [ok2](target.md)\n')
        p = self.commit('valid link')
        self.assertIn('PASS doc-link', p.stderr)

    def test_broken_anchor_warns(self):
        self.set_index('# Index\n\n[bad](target.md#no-such-heading)\n')
        p = self.commit('broken anchor')
        self.assert_warns(p, 'no-such-heading')
        self.assertIn('锚点不对应任何标题', p.stderr)

    def test_valid_cjk_anchor_passes(self):
        self.set_index('# Index\n\n[ok](target.md#2-协程注册与调用语法)\n')
        p = self.commit('valid cjk anchor')
        self.assertIn('PASS doc-link', p.stderr)

    def test_pure_anchor_same_file(self):
        self.set_index('# Index\n\n## Section\n\n[ok](#section)\n')
        p = self.commit('pure anchor ok')
        self.assertIn('PASS doc-link', p.stderr)
        self.set_index('# Index\n\n## Section\n\n[bad](#nope)\n')
        p = self.commit('pure anchor bad')
        self.assert_warns(p, '#nope')

    def test_fenced_code_link_ignored(self):
        self.set_index('# Index\n\n```\n[bad](missing.md)\n```\n')
        p = self.commit('fenced ignored')
        self.assertIn('PASS doc-link', p.stderr)

    def test_external_link_ignored(self):
        self.set_index('# Index\n\n[x](https://example.com/a) [y](mailto:a@b.c)\n')
        p = self.commit('external ignored')
        self.assertIn('PASS doc-link', p.stderr)

    # --- 白名单机制（不内置仓库结构）---

    def test_third_party_candidate_then_allow(self):
        # 不再硬编码跳过 third-party：默认产出候选（warn），行内 allow 放行
        self.set_index('# Index\n\n[x](../third-party/pub/README.md)\n')
        p = self.commit('third-party candidate')
        self.assert_warns(p, 'third-party/pub/README.md')
        self.set_index('# Index\n\n[x](../third-party/pub/README.md) <!-- doc-link:allow -->\n')
        p = self.commit('third-party allowed')
        self.assertIn('PASS doc-link', p.stderr)

    def test_allow_marker_line_level(self):
        self.set_index('# Index\n\n[bad](missing.md) <!-- doc-link:allow -->\n[bad2](gone.md)\n')
        p = self.commit('allow one line')
        self.assert_warns(p, 'gone.md')
        self.assertNotIn('missing.md', p.stderr)   # 被 allow 的那行不报

    def test_scope_exclude_file_level(self):
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('doc-link',), push=(),
                             extra='[scope]\nexclude = ["docs/index.md"]\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.set_index('# Index\n\n[bad](missing.md)\n')
        p = self.commit('scope excluded')
        self.assertIn('PASS doc-link', p.stderr)   # 文件被 scope.exclude，不扫描

    def test_warn_only_enforced(self):
        self.put('.config/lint.toml',
                 config_text(scan=(), commit=('doc-link',), push=(),
                             extra='[rules.doc-link]\nlevel = "error"\n'), root=self.repo)
        self.git('add', '.config/lint.toml')
        self.set_index('# Index\n\n[ok](target.md)\n')
        p = self.commit('try error level', ok=False)
        self.assertNotEqual(p.returncode, 0, p.stderr)   # git 因 hook 失败而中止提交
        self.assertIn('warning-only', p.stderr)

    # --- 独立审查缺陷的逐条回归 ---

    def test_binary_image_link_passes(self):
        with open(os.path.join(self.repo, 'docs/pic.png'), 'wb') as fh:
            fh.write(b'\x89PNG\r\n\x1a\n' + b'\x00\xff\xfe' * 16)
        self.git('add', 'docs/pic.png')
        self.set_index('# Index\n\n![图](pic.png)\n')
        p = self.commit('image ok')
        self.assertIn('PASS doc-link', p.stderr)

    def test_four_backtick_fence(self):
        self.set_index('# Index\n\n````\n```\n[bad](missing.md)\n````\n\n[real](gone.md)\n')
        p = self.commit('four fence')
        self.assert_warns(p, 'gone.md')           # 围栏后的真实断链被捕获
        self.assertNotIn('missing.md', p.stderr)  # 围栏内的示例断链被忽略

    def test_duplicate_heading_anchor(self):
        self.put('docs/target.md', '# T\n\n## 安装\n\nx\n\n## 安装\n\ny\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#安装-1)\n')
        p = self.commit('dup anchor')
        self.assertIn('PASS doc-link', p.stderr)

    def test_percent_encoded_path(self):
        self.put('docs/a b.md', '# Space\n', root=self.repo)
        self.git('add', 'docs/a b.md')
        self.set_index('# Index\n\n[a](a%20b.md)\n')
        p = self.commit('percent path')
        self.assertIn('PASS doc-link', p.stderr)

    def test_inline_code_link_ignored(self):
        self.set_index('# Index\n\n展示 `[例](missing.md)` 不是链接\n')
        p = self.commit('inline code')
        self.assertIn('PASS doc-link', p.stderr)

    def test_paren_in_path(self):
        self.put('docs/a(b).md', '# Paren\n', root=self.repo)
        self.git('add', 'docs/a(b).md')
        self.set_index('# Index\n\n[x](a(b).md)\n')
        p = self.commit('paren path')
        self.assertIn('PASS doc-link', p.stderr)

    def test_emphasis_heading_anchor(self):
        self.put('docs/target.md', '# T\n\n## _安装_\n\nbody\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#安装)\n')
        p = self.commit('emphasis heading')
        self.assertIn('PASS doc-link', p.stderr)

    def test_nested_paren_path(self):
        self.put('docs/a(b(c)).md', '# Deep\n', root=self.repo)
        self.git('add', 'docs/a(b(c)).md')
        self.set_index('# Index\n\n[x](a(b(c)).md)\n')
        p = self.commit('nested paren ok')
        self.assertIn('PASS doc-link', p.stderr)
        self.set_index('# Index\n\n[x](a(b(c)).md) [y](no(deep).md)\n')
        p = self.commit('nested paren broken')
        self.assert_warns(p, 'no(deep).md')

    def test_crossline_code_span_ignored(self):
        self.set_index('# Index\n\n`start\n[example](missing.md)\nend`\n')
        p = self.commit('crossline code')
        self.assertIn('PASS doc-link', p.stderr)

    def test_duplicate_collision_anchor(self):
        self.put('docs/target.md', '# x\n\n# x-1\n\n# x\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#x-2)\n')
        p = self.commit('dup collision')
        self.assertIn('PASS doc-link', p.stderr)

    def test_double_underscore_heading(self):
        self.put('docs/target.md', '# T\n\n## __strong__\n\nbody\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#strong)\n')
        p = self.commit('double underscore')
        self.assertIn('PASS doc-link', p.stderr)

    def test_setext_fence_no_ghost(self):
        self.put('docs/target.md', 'Ghost\n```\ncode\n```\n---\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#ghost)\n')
        p = self.commit('setext fence')
        self.assert_warns(p, '锚点不对应任何标题')

    def test_fence_info_backtick_not_fence(self):
        self.set_index('# Index\n\n```code`tail\n\n[x](gone.md)\n')
        p = self.commit('fence info backtick')
        self.assert_warns(p, 'gone.md')

    # --- A 方案便宜正确性修复的逐条回归 ---

    def test_heading_inline_code_anchor(self):
        self.put('docs/target.md', '# Use `pip`\n\nbody\n', root=self.repo)
        self.git('add', 'docs/target.md')
        self.set_index('# Index\n\n[a](target.md#use-pip)\n')
        p = self.commit('heading code slug')
        self.assertIn('PASS doc-link', p.stderr)   # 标题代码内容参与 slug

    def test_escaped_paren_path(self):
        self.put('docs/a(b).md', '# Paren\n', root=self.repo)
        self.git('add', 'docs/a(b).md')
        self.set_index('# Index\n\n[x](a\\(b\\).md)\n')
        p = self.commit('escaped paren')
        self.assertIn('PASS doc-link', p.stderr)   # 转义括号还原为 a(b).md

    def test_indented_closing_fence(self):
        # 4 前导空格不能闭栏（CommonMark ≤3）：gone.md 仍在围栏内，被忽略
        self.set_index('# Index\n\n```\n    ```\n[x](gone.md)\n```\n')
        p = self.commit('indented close')
        self.assertIn('PASS doc-link', p.stderr)

    def test_code_span_inner_backtick(self):
        # 双反引号 span 内的单反引号不应与末尾孤悬反引号重新配对而掩掉正文链接
        self.set_index('# Index\n\n``a ` b`` [x](gone.md) `\n')
        p = self.commit('inner backtick')
        self.assert_warns(p, 'gone.md')

    def test_link_title(self):
        self.set_index('# Index\n\n[x](gone.md "title") [y](target.md (paren title))\n')
        p = self.commit('link title')
        self.assert_warns(p, 'gone.md')
        self.assertNotIn('target.md', p.stderr)    # 带标题的合法链接不误报

    # --- 围栏制表符（tab）正确性回归 ---

    def test_closing_fence_trailing_tab(self):
        # 闭栏后允许 tab：```<tab> 应闭栏，后续正文断链须被检出
        self.set_index('# Index\n\n```py\npass\n```\t\n[x](missing.md)\n[y](also-missing.md)\n')
        p = self.commit('close tab')
        self.assert_warns(p, 'missing.md')
        self.assertIn('also-missing.md', p.stderr)

    def test_leading_tab_not_fence_open(self):
        # 行首 tab（=4 空格）不是合法开栏：后续正文断链须被检出
        self.set_index('# Index\n\n\t```\n[x](missing.md)\n')
        p = self.commit('leading tab')
        self.assert_warns(p, 'missing.md')


if __name__ == '__main__':
    unittest.main()