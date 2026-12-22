# GitHub Issues

使用 `gh` 在 `HeZai/imgskim` 读写工单和规格。每次会话首次建单前运行
`gh repo view --json nameWithOwner`。若目标仓库不符，先向用户确认。

## 工单操作

- 发布规格或工单用 `gh issue create --title "标题" --body "正文"`。多行正文用 `--body-file -` 配合 heredoc。
- 读取工单用 `gh issue view <编号> --json number,title,body,labels,comments`。
- 列出待处理工单用 `gh issue list --state open`，按需加 `--label` 筛选。
- 调整标签用 `gh issue edit <编号> --add-label <新标签> --remove-label <旧标签>`。
- 关闭前先用 `gh issue comment <编号> --body "原因"` 说明，再运行 `gh issue close <编号>`。

## 子工单与依赖

- 创建时用 `--parent <父单号>` 和 `--blocked-by <阻塞单号>` 建立 GitHub 原生关系。
- 已有工单用 `gh issue edit <父单号> --add-sub-issue <子单号>` 和
  `gh issue edit <子单号> --add-blocked-by <阻塞单号>`。
- 用 `gh api repos/HeZai/imgskim/issues/<编号> --jq .issue_dependencies_summary.blocked_by`
  查询未关闭的阻塞工单数。结果为 0 才表示阻塞已解除。
- 仅在原生关系不可用时，在子单正文开头写 `Part of #<父单号>` 或 `Blocked by: #<阻塞单号>`，
  并在父单任务列表中列出子单。

## PR 分诊

**PRs as a request surface: no.**

默认不把外部 PR 加入分诊队列。工单与 PR 共用编号，类型不明时先用
`gh pr view <编号>` 核实，再按需读取工单。

## Wayfinder

用带 `wayfinder:map` 标签的工单记录笔记、决策和待解问题。子单按类型标记
`wayfinder:research`、`wayfinder:prototype`、`wayfinder:grilling` 或 `wayfinder:task`。
按父单顺序选择首个未关闭、无人负责且无阻塞的子单，用 `gh issue edit <编号> --add-assignee @me`
认领。完成后评论并关闭子单，将结论和链接补入父单的 `Decisions so far`。
