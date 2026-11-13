# 实测验收报告

验收日期：2026-11-14（Asia/Shanghai）。原始 JSON 使用 UTC 时间。

范围：Linux 本机、固定 10 个 Python 缺陷样例、单 Worker、真实 Docker、真实 DeepSeek HTTP 调用。模型成功任务使用最终的控制端行为检查版本。

## 最终结果

| 验收项 | 实测结果 |
| --- | --- |
| 完整 pytest，启用 Docker | 41 passed，另有 10 个 catalog subtests passed |
| 固定基线 / 参考修复 | 10/10 基线被拒绝，10/10 参考修复通过 |
| 真实模型 benchmark | 10/10 succeeded，全部 cleanup_status=clean |
| 原始 unittest / 控制端行为检查 | 20 / 44 项通过 |
| 模型调用 / 总 tokens | 32 次 HTTP 200 / 16,624 tokens |
| 单任务平均耗时 | 5.764 秒，不含排队 |
| 修复沙箱平均创建与输入准备耗时 | 0.4647 秒 |
| benchmark 总耗时 | 58.795 秒，串行 Worker |
| 真实 API 运行中取消 | 1 次模型成功响应后取消，0.249 秒到终态，清理成功 |
| 浏览器 | 实际提交 retry 并成功；事件、按钮状态、4 类下载正常；无页面 JS 错误；桌面/手机宽度无横向溢出 |
| 静态检查 | Ruff check、format check 通过 |
| 密钥排除 | .env 权限 0600；源代码、文档和任务产物扫描无实际 Key |

模型为 `deepseek-flash`，由 Research-Copilot 中的配置按用户授权复制到忽略的本地 `.env`。累计 tokens 来自提供方 usage，不以估算值替代。浏览器额外任务和取消任务不计入上述 10 个任务的分母与成本。

## 真实模型逐任务结果

| case | 状态 | 耗时 s | API 次数 | tokens | 行为检查 |
| --- | --- | ---: | ---: | ---: | ---: |
| slugify | succeeded | 5.451 | 3 | 1377 | 4 |
| merge_intervals | succeeded | 6.542 | 4 | 2427 | 4 |
| chunking | succeeded | 5.201 | 3 | 1375 | 4 |
| csv_fields | succeeded | 7.843 | 3 | 2138 | 4 |
| deduplicate | succeeded | 5.277 | 3 | 1368 | 4 |
| binary_search | succeeded | 5.452 | 3 | 1548 | 5 |
| pagination | succeeded | 4.925 | 3 | 1479 | 5 |
| clamp | succeeded | 5.458 | 3 | 1616 | 5 |
| flatten | succeeded | 6.559 | 4 | 1822 | 4 |
| retry | succeeded | 4.932 | 3 | 1474 | 5 |

每个任务使用两个不同容器，补丁在新容器中由原始基线重放。具体 task ID、baseline commit、image ID、HTTP 状态和耗时见 [live.json](evidence/live.json)。

## 故障与边界验证

- 8 个并发领取线程只领取同一任务一次；重复幂等提交不生成重复任务。
- 排队取消与运行中取消、终态规则、队列与事件分页上限、重启持久化。
- 真实子进程 SIGKILL 后，下一 Worker 将中断任务标记失败并回收存活容器；其他安装实例的容器保留。
- 子进程与命令超时、取消后整容器销毁；禁网、非 root、只读根、资源参数及无宿主挂载。
- 一百万字符输出被截断并有界保存；符号链接、FIFO、测试修改和额外文件被拒绝。
- 禁用 unittest 断言、伪造 Ran/OK、os._exit(0) 均不能得到成功判定。
- retry 仅修复循环上界但漏掉异常耗尽逻辑的补丁被拒绝。
- 大于 100 条历史任务后的清理状态仍可恢复；结果下载直接反映数据库状态。

## 审查与证据

独立审查先发现测试结果可伪造、retry 检查不完整、历史清理记录遗漏，修复并增加回归后复审通过。复审单独执行了 33 项测试和全部 10 对基线/参考修复；详见 [初审](reviews/initial.md) 和 [复审](reviews/follow-up.md)。

可复现命令在 [README](../README.md)。证据包括 [pytest](evidence/pytest.txt)、[固定样例](evidence/catalog.json)、[真实取消](evidence/cancel.json)、[浏览器真实提交](evidence/browser-live.json)、[浏览器只读检查](evidence/browser.json)、[密钥扫描](evidence/secret-scan.json)。完整轨迹和截图留在本地 `.data`，不提交含运行内容的原始数据库。

## 结果的适用范围

这些是 10 个小型、自建、公开规格的确定性 Python 样例，不是 SWE-bench，也不能代表任意仓库、复杂依赖或真实业务缺陷修复率。只证明这套受控任务流程在本机能够完成真实模型、Docker、API 和页面闭环。Docker 共享内核；控制端有限行为检查不提供任意恶意程序的形式化安全或正确性保证。GitHub Actions 仅已配置，尚未上传执行。
