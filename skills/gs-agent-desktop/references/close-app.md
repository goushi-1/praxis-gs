# 请求应用正常退出

适用于 Windows x64 上已通过[主窗口清单](window-inventory.md)精确绑定、位于后台、只有一个应用主窗口、能独立核实保存状态的应用实例。多个同名进程必须指定原 PID 和进程实例。不能把标题里的星号、某个编辑框、某一份落盘文件或一个按钮的外观当作整个实例的保存证明。

`document_state` 是由应用提供的实时只读查询。每次重新读取，返回三元组 `(document_id, revision_id, dirty)`。前两项须为非空字符串，分别代表当前文档身份以及覆盖该应用全部打开内容的状态版本。第三项须为布尔值，任一打开文档、标签页或待提交的修改未保存时为 `True`。无法保证完整性时，不调用退出入口，不传缓存结果或伪造“已保存”的回调。GS 不记录文档标识、版本内容和读取异常中的业务原文。

```python
def preview_exit(win, read_application_state):
    return win.close_app(document_state=read_application_state)


def exit_requested_application(win, read_application_state):
    return win.close_app(mode="background", authorized=True,
                         document_state=read_application_state, timeout_ms=5000)
```

- 默认只读只返回预览。实际退出必须有针对该应用实例的任务授权，在 `DesktopTask(write=True)` 中执行。任务明确包含正常退出且内容已保存时，可以沿用这次授权。
- 只允许一个额外的系统默认输入法窗口。须由 [ImmGetDefaultIMEWnd](https://learn.microsoft.com/en-us/windows/win32/api/imm/nf-imm-immgetdefaultimewnd) 确认句柄、同进程同线程、归属主窗、隐藏、禁用且无面积。每次清单和派发前都要一致。类名相同或证据不全仍拒绝。不会读取输入法内容或向辅助窗发送消息。
- 当另一个窗口、对话框、托盘辅助窗口或权限问题使范围不再明确时，停在发送前。前台窗口发生变化、用户接管或有待核实动作时同样停止。不会抢焦点或隐藏用户窗口。
- 应用版本、窗口身份和可操作范围通过复查后，最多向这个 HWND 投递一次 `WM_CLOSE`。从预检到核实退出始终持有同一进程句柄，检查创建时间和句柄的等待状态。运行中进程的退出时间字段不能证明退出。等待失败或无权限时停止，只有证实原实例退出或被替换才废止该进程的全部旧窗口授权。最后一次枚举也会核对拥有者，若已证实进程或线程更换，旧窗口与别名立即失效。提交请求与进程退出分开报告。进程退出也不能证明某个项目保存成功。
- 应用拒绝关闭、显示提示框、隐藏到托盘或超过时限时，不能强制退出或自动回答。送达不明时保持暂停，普通恢复不能重放。由用户核实仍在运行的实例及其提示，后续事项从新任务重新定位。
- 此入口不发布到同一 PID 的其他窗口，不实现强制结束进程。应用无法提供可信版本与未保存状态时，保留只读诊断。外部状态与窗口消息无法构成原子事务，变更频繁时应使用应用自身具备并发校验的接口。
