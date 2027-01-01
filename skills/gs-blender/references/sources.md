# 离线资料的版本与来源

[Blender Agent Skill 固定版](https://github.com/LevyBytes/AI-SKILL-blender/tree/8b2d659fa198fdedde9dffbfc5c4e64f26c1dd8f) 由 David Levy（LevyBytes）和该项目贡献者维护。其 [references 目录](https://github.com/LevyBytes/AI-SKILL-blender/tree/8b2d659fa198fdedde9dffbfc5c4e64f26c1dd8f/references) 基于 Blender 5.1。历史发布说明仍按原页所列版本使用。

2027-01-01，Praxis GS 将该目录的相对路径和原文整理成只读的 [gzip 压缩 JSON](upstream/pages.json.gz)，包括手册、API、专题索引和示例。解压后的对象将路径映射到 UTF-8 文本。保留原始文件内容，示例仅供阅读。另行编写中文入口、检索程序和实践笔记。未引入旧版的多重 Skill 入口、上游安装步骤或运行环境。

- [来源与校验值](upstream/source.json) 固定上游提交、Blender 版本、条目数、解压后内容和许可文件摘要。执行 `python -B scripts/lookup.py --check` 可离线核对完整性。来源可信性仍需对照上游提交。
- 随包资料按该上游版本提供的 [MIT](upstream/LICENSE-MIT) 或 [Apache 2.0](upstream/LICENSE-APACHE) 使用，保留[原作者声明](upstream/NOTICE)。上述条款对应这批资料。原始 Blender 项目及文档保留各自的权利声明。
- 这些笔记是对资料的整理。精确行为以目标版本的 [Blender 手册](https://docs.blender.org/manual/en/5.1/)、[Python API](https://docs.blender.org/api/5.1/) 或同版宿主实测为依据。与实践冲突时记录双方版本、最小复现和正确适用范围。
