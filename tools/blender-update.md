# 维护 gs-Blender

## 检查上游

先核对 [Praxis GS 的主分支](https://github.com/goushi-1/praxis-gs)、[固定信息](../skills/gs-blender/references/upstream/source.json) 和 [Blender Agent Skill](https://github.com/LevyBytes/AI-SKILL-blender) 的默认分支。比较现有提交至候选提交的历史、许可证、版本说明、数据格式、删除的主题和能力差异。查看 PR 时重新核对基线。不要执行下载包内的程序。

```sh
git ls-remote https://github.com/LevyBytes/AI-SKILL-blender.git refs/heads/main
```

从 GitHub 下载对应提交的源码 ZIP，下载地址为 `https://codeload.github.com/LevyBytes/AI-SKILL-blender/zip/<完整提交>`。独立核对提交与 Git 文件树。ZIP 注释只能发现版本拿错，不能证明来源可信。以下示例使用首次引入的版本，更新时换成实际提交与资料声明的 Blender 版本。

```sh
python -B tools/blender_snapshot.py upstream.zip --commit 8b2d659fa198fdedde9dffbfc5c4e64f26c1dd8f --blender 5.1
```

默认只比对。追加 `--out candidate` 可在新目录生成候选。脚本将上游的 `references/` 转为以路径为键的 UTF-8 文本，并保留授权文件。它检查格式、版本、许可变化、原件完整性和目录结构。遇到新结构或许可变化，先人工复核再调整工具。比较解压后的摘要和页面内容，压缩文件的字节可能随运行环境变化。

## 实测与取舍

1. 在临时分支中只替换 `skills/gs-blender/references/upstream/` 下的候选文件，独立审查页面差异。入口、中文检索词与实践记录分别管理，仍引用旧版本的说明也要更新。
2. 用相同的查询和测试场景比较现版、上游和候选。至少覆盖原有六类任务、找不到的接口、错误版本、共享数据和保存复开。参考资料、宿主实测与视觉验收分别报告。
3. 上游表现更好时采用上游，删去多余补丁，保留有价值的反例和结果检查。有退步时按功能保留旧实现并记录原因。若只改说明或没有实际收益，不必重做资料包。
4. 新实践从[实践记录](../skills/gs-blender/references/practice.md)的格式开始，使用可分享的最小案例。实践更新可以独立于上游版本提交。
5. 运行以下检查。在隔离的用户目录执行 `artifex.py skill-only --skill gs-blender` 和 `artifex.py audit --skill gs-blender`，核对只装入这个技能。检查通过后送审。合并后由安装者更新客户端。要退回时从已审查的旧提交恢复整个技能及对应测试。

```sh
python -B skills/gs-blender/scripts/lookup.py --check
python -B -m unittest -v test_blender test_artifex
```

可选的[宿主测试](../tests/blender/background.py)使用独立后台进程和出厂场景。请把临时目录和 Blender 用户目录指向隔离位置，不给命令追加真实文件。它会在临时目录保存并复开自建场景，检查共享材质、修改器求值和动作帧值。已在 5.3.1 运行。测试不覆盖交互式 UI 或导出器。

```sh
blender --background --factory-startup --disable-autoexec --offline-mode --python-exit-code 2 --python tests/blender/background.py
```
