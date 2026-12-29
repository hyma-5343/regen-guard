# 项目交接

## 1. 目标与验收

实现独立生成器的候选目录检查与安全应用原型。保留 Markdown 指定区块外的当前内容，对区块与整份资产做基线、当前、候选三方比较。冲突时整批停止，成功时推进基线。

## 2. 已实现

- `regen_guard.py` 提供 `init`、`check`、`apply` 和 `recover`，以及 JSON 输出与退出码。
- `demo.py` 使用临时自建数据完成可复现示例，也支持输出到新目录供查看。
- `test_regen_guard.py` 包含正常入口、失败回滚与中断恢复回归。
- `pyproject.toml` 提供本地安装和控制台入口。
- `README.md` 说明使用流程、现有工具分工与当前边界。

## 3. 验证方法

```sh
python -m unittest -v
python demo.py
python demo.py --output demo-work
python regen_guard.py check --root demo-work/project --proposal demo-work/generated --json
```

检查 `.github/workflows/tests.yml` 中的 Windows 与 Ubuntu 任务结果。符号链接测试在没有创建权限的平台上会跳过，其他平台应实际执行。

## 4. 下一步

1. 用一个公开的实际生成器接入示例检验维护成本，保持用户数据本地化。
2. 根据真实使用反馈设计受管清单迁移和基线迁移，避免以隐式重置绕过冲突。
3. 评估新增和删除文件的恢复语义，再扩展当前已有文件的接口。

## 5. 约束

- 当前测试数据均为自建示例，仓库只含公开项目源码。
- 运行时不访问网络，不执行用户提供的生成代码。
- `.regen-guard/` 包含恢复备份，须保持本地并加入使用者项目的忽略规则。
- 自身命令之间使用操作系统锁。外部编辑器仍应在应用期间暂停对同一批文件写入。
- 多文件更新通过日志支持进程中断恢复，完整事务的断电原子性尚无保证。
