# Regen Guard

**自动生成内容更新前，先保住维护者的手工修改。**

A local preflight and apply tool for generated Markdown blocks and whole-file assets. Python 3.10+ · 标准库运行 · MIT

你精修了 README 的介绍，生成器下一次运行却重新输出了整份文件。你压缩过封面，定时脚本又带回了旧图。Regen Guard 把更新分成三个可以检查的步骤。

```mermaid
flowchart LR
    A[生成器输出到候选目录] --> B[对照已接受基线与当前文件]
    B --> C{指定区域是否有冲突}
    C -->|安全| D[更新区块并保留手写正文]
    C -->|冲突| E[报告冲突，等待人工处理]
```

| 遇到的情况 | 实际处理 |
| --- | --- |
| 生成器重新输出了整份 README | 只取配置中的区块内容，保留当前文件的区块外字节 |
| 维护者修改了图片，生成器仍输出原图 | 保留维护者的版本 |
| 维护者与生成器同时修改同一图片或区块 | 整批停止，退出码为 `1` |
| 写入第二个文件时失败 | 尝试回滚已经写入的文件 |
| 进程在写入途中被终止 | 保留本地恢复记录，使用 `recover` 回滚 |

## 一分钟试运行

下载仓库或克隆后，在项目目录运行。Windows 也可以将命令中的 `python` 换成已安装的 Python 启动命令。

```sh
git clone https://github.com/hyma-5343/regen-guard.git
cd regen-guard
python demo.py
```

示例使用临时目录和自建数据，实际执行初始化、冲突拒绝、成功更新和重复运行。

```text
1. Changed asset + new generated asset -> conflict; project files preserved.
2. Unchanged generated asset -> local compressed asset preserved.
3. Stats updated from 12 to 18; hand-maintained introduction preserved.
4. Repeated apply -> zero file updates.
```

想检查生成的文件，可以保留示例。目标目录需要尚未存在。

```sh
python demo.py --output demo-work
python regen_guard.py check --root demo-work/project --proposal demo-work/generated --json
```

## 接入现有生成器

### 1. 声明允许更新的位置

在需要维护的项目根目录创建 `.regen-guard.json`。区块名使用英文、数字、下划线、点或连字符。

```json
{
  "version": 1,
  "files": [
    {"path": "README.md", "blocks": ["stats"]},
    {"path": "docs/cover.png", "mode": "file"}
  ]
}
```

给 README 中允许生成器更新的部分添加独占一行的标记。标记外的文字由维护者控制。

```markdown
# 我的项目

这里是手工编写的项目介绍。

<!-- regen-guard:begin stats -->
已通过检查 12 项。
<!-- regen-guard:end stats -->

这里是手工编写的使用说明。
```

`mode=file` 适用于图片和其他需要整份比较的文件。将 `.regen-guard/` 加入你自己项目的 `.gitignore`。它存放基线、锁和可能包含文件原文的恢复备份。

### 2. 记录一个已确认的生成版本

在首次手工修改之前，确认当前文件是你接受的初始生成版本，再执行初始化。基线记录配置和各个受管单元的 SHA-256。

```sh
python regen_guard.py init --root .
```

初始化完成后，你可以继续编辑正文、压缩图片。基线会在成功接受后续候选时推进。

### 3. 让生成器输出到候选目录

把现有生成器的目标改为 `generated/`，保持相同的文件相对路径。配置中的每份文件都需要出现在候选目录中，Markdown 也需要相同的区块名。

```text
my-project/
  .regen-guard.json
  README.md
  docs/cover.png
  generated/
    README.md
    docs/cover.png
```

生成器应先完成输出。更新期间请让其他编辑器和进程停止写入这些受管文件。Regen Guard 会取得自身命令之间的项目锁，并在写入前再次检查文件。

### 4. 先检查，再应用

```sh
python regen_guard.py check --root . --proposal generated
python regen_guard.py apply --root . --proposal generated
```

`check` 检查整批文件，保持项目正文与基线内容。`apply` 会重新计算候选，任一受管单元存在冲突时整批停止。候选目录中未声明的文件、以及候选 Markdown 中未声明的区块都不会写入项目。

| 状态 | 含义 |
| --- | --- |
| `update` | 当前单元仍等于基线，可以接受生成器的新内容 |
| `preserved` | 只有维护者改过，保留当前内容 |
| `adopted` | 当前和候选已相同，将该内容记录为新基线 |
| `unchanged` | 当前、候选、基线一致 |
| `conflict` | 当前和候选分别改过，且结果不同 |

发生冲突时，人工确定需要保留的内容。对区块可以先把当前和候选合并成相同版本。对整份图片可以把选定的版本同步到当前和候选，再次执行检查。

## 中断恢复与自动化接入

```sh
python regen_guard.py recover --root .
python regen_guard.py check --root . --proposal generated --json
```

多文件应用采用逐文件替换和事务记录。正常写入失败会尝试自动回滚。进程意外退出后，`recover` 会先检查文件仍为事务前或事务写入的版本，再恢复事务前的内容。若中断后又有人编辑过文件，恢复会停止并保留备份供人工处理。

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令成功，或候选可安全应用 |
| `1` | 内容冲突，整批未应用 |
| `2` | 配置、基线、路径、文件或恢复状态异常 |

`--json` 输出相对路径、区块名和状态。错误输出会隐藏底层文件系统异常中的绝对路径。运行时保留在本机的基线、候选和恢复目录仍应按项目自身的数据敏感程度保管。

如需安装控制台命令，可以在本地执行 `python -m pip install .`，之后使用 `regen-guard check ...`。仓库源码也可直接运行。

## 与现有工具的分工

| 工具 | 已有能力 | 如何选择 |
| --- | --- | --- |
| Copier | 模板生成、后续更新和冲突处理 | 已使用 Copier 的项目优先使用它的更新流程。[上游文档](https://copier.readthedocs.io/en/stable/updating/) |
| Cruft | 跟踪 Cookiecutter 模板版本并应用更新补丁 | 适合持续跟进上游模板。[上游项目](https://github.com/cruft/cruft) |
| Cog | 在文本文件内执行生成代码，支持输出校验 | 适合让生成逻辑直接靠近文档内容。[上游文档](https://cog.readthedocs.io/en/latest/running.html) |
| terraform-docs | 将 Terraform 文档注入指定区块 | Terraform 模块文档可以直接使用其注入功能。[上游文档](https://terraform-docs.io/user-guide/configuration/output/) |
| Regen Guard | 对独立生成器的候选目录做区块和整份资产的基线比较 | 适合已有生成器、同时维护手写说明和图片的项目 |

本项目的范围集中在候选输出检查与应用。生成内容仍由现有脚本或工具负责，文本比较以完整区块为单位。

## 当前范围

当前为 `0.1.0` 原型，支持 UTF-8 文本的指定区块、已有整份文件、LF 与 CRLF，以及 Windows 和 POSIX 的命令锁实现。路径统一采用 `/`，拒绝越界、符号链接、Windows junction 和大小写重名。每份文件上限 16 MiB，每棵受管文件集合上限 48 MiB。

受管清单和区块名在初始化后保持固定。需要调整清单时，应先备份并人工确认新的基线。新增文件、删除文件、区块内逐行合并、跨机器基线同步和断电持久性保证属于后续工作。外部生成器直接覆盖项目文件时，需要先调整它的输出流程。

## 开发与验证

```sh
python -m unittest -v
python demo.py
```

测试覆盖正文保留、图片冲突、多个区块、中文路径、换行符、基线漂移、真实 CLI 退出码、互斥锁、写入失败回滚、中断恢复及恢复时的再次编辑。GitHub Actions 在 Windows 与 Ubuntu 上运行相同测试。

代码与测试采用 Python 标准库。项目使用 MIT 许可证。后续接手可以从 [HANDOFF.md](HANDOFF.md) 查看接口、验证方法和优先事项。
