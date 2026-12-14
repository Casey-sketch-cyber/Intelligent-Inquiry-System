"""把本次执行器及其子进程绑定到独立的 Windows 作业对象。"""
import msvcrt
import subprocess
import uuid
from contextlib import ExitStack

import win32api
import win32con
import win32event
import win32job
import win32process


class Executor:
    """先绑定再启动，覆盖虚拟环境启动器派生的 Python 和 Playwright 进程。"""

    def __init__(self, command, *, cwd, env, output):
        self.job = win32job.CreateJobObject(None, "TianxinExecutor-" + uuid.uuid4().hex)
        self.returncode = None
        with ExitStack() as stack:
            current = win32api.GetCurrentProcess()

            def inherit(stream):
                handle = win32api.DuplicateHandle(current, msvcrt.get_osfhandle(stream.fileno()),
                                                  current, 0, True, win32con.DUPLICATE_SAME_ACCESS)
                stack.callback(handle.Close)
                return handle

            startup = win32process.STARTUPINFO()
            startup.dwFlags = win32con.STARTF_USESTDHANDLES
            startup.hStdInput = inherit(stack.enter_context(open("NUL", "rb")))
            startup.hStdOutput = startup.hStdError = inherit(output)
            process, thread, _, _ = win32process.CreateProcess(
                command[0], subprocess.list2cmdline(command), None, None, True,
                win32con.CREATE_SUSPENDED | subprocess.CREATE_NO_WINDOW | win32con.CREATE_UNICODE_ENVIRONMENT,
                env, str(cwd), startup)
            stack.callback(thread.Close)
            try:
                win32job.AssignProcessToJobObject(self.job, process)
                win32process.ResumeThread(thread)
            except BaseException:
                win32api.TerminateProcess(process, 1)
                raise
            self.process = process

    def poll(self):
        if self.returncode is None and win32event.WaitForSingleObject(self.process, 0) == win32event.WAIT_OBJECT_0:
            self.returncode = win32process.GetExitCodeProcess(self.process)
        return self.returncode

    def kill(self):
        # 只结束本服务启动的这一组进程，绝不按名称或重新查到的 PID 结束 QQ、Edge。
        win32job.TerminateJobObject(self.job, 1)
