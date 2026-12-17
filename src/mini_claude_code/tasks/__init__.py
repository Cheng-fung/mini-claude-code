from mini_claude_code.tasks.background import (
    collect_background_results,
    should_run_background,
    start_background_task,
)
from mini_claude_code.tasks.board import (
    CLAIM_TASK_TOOL,
    COMPLETE_TASK_TOOL,
    CREATE_TASK_TOOL,
    GET_TASK_TOOL,
    LIST_TASKS_TOOL,
    Task,
    TaskStatus,
    can_start,
    claim_task,
    complete_task,
    create_task,
    get_task,
    list_tasks,
    load_task,
    run_claim_task,
    run_complete_task,
    run_create_task,
    run_get_task,
    run_list_tasks,
)

TASK_TOOLS = [CREATE_TASK_TOOL, LIST_TASKS_TOOL, GET_TASK_TOOL, CLAIM_TASK_TOOL, COMPLETE_TASK_TOOL]

TASK_TOOL_HANDLERS = {
    CREATE_TASK_TOOL["name"]: run_create_task,
    LIST_TASKS_TOOL["name"]: run_list_tasks,
    GET_TASK_TOOL["name"]: run_get_task,
    CLAIM_TASK_TOOL["name"]: run_claim_task,
    COMPLETE_TASK_TOOL["name"]: run_complete_task,
}

__all__ = [
    "TASK_TOOLS",
    "TASK_TOOL_HANDLERS",
    "Task",
    "TaskStatus",
    "can_start",
    "claim_task",
    "collect_background_results",
    "complete_task",
    "create_task",
    "get_task",
    "list_tasks",
    "load_task",
    "should_run_background",
    "start_background_task",
]
