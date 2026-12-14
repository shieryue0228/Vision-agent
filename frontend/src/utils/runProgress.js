// 恢复流和首次流使用同一套状态更新规则，以 task_id 区分重复工具。
export function reduceRunProgress(previous, event) {
  switch (event.type) {
    case 'plan_created':
    case 'plan_updated':
    case 'interrupt':
      return {
        ...previous, plan: event.plan, version: event.plan_version,
        statuses: event.task_statuses, reason: event.reason ?? previous.reason,
        waiting: event.type === 'interrupt' ? event : null,
      }
    case 'replanning':
      return { ...previous, reason: event.reason }
    case 'task_start':
    case 'task_end':
    case 'task_retry':
      return {
        ...previous,
        statuses: {
          ...previous.statuses,
          [event.task_id]: event.status ?? (event.type === 'task_retry' ? 'retrying' : 'running'),
        },
      }
    case 'done':
      return {
        ...previous, waiting: null, plan: event.report.plan || previous.plan,
        version: event.report.plan_version || previous.version,
        statuses: event.report.task_statuses || previous.statuses,
      }
    default:
      return previous
  }
}
