"""Windows operations console for the private teacher portal."""
import queue
import os
import threading
import tkinter as tk
from tkinter import messagebox
from tkinter.scrolledtext import ScrolledText

if __package__:
    from . import connection, verify_teacher, publish
else:
    import connection, verify_teacher, publish


class Window:
    def __init__(self, root):
        self.root = root
        self.jobs = queue.Queue()
        self.busy = False
        root.title('熊家学情  ·  云端运维')
        root.configure(bg='#f3f6f5')
        root.option_add('*Font', '{Microsoft YaHei UI} 10')
        header = tk.Frame(root, bg='#123c36', padx=26, pady=18)
        header.pack(fill='x')
        tk.Label(header, text='云端运维', font=('Microsoft YaHei UI', 17, 'bold'),
                 fg='white', bg='#123c36').pack(side='left')
        self.state = tk.Label(header, text='等待检查', fg='#d2ede3', bg='#123c36')
        self.state.pack(side='right')
        panel = tk.Frame(root, bg='#ffffff', padx=20, pady=18)
        panel.pack(fill='both', expand=True, padx=22, pady=20)
        tk.Label(panel, text='云端教师端', fg='#193c35', bg='white',
                 font=('Microsoft YaHei UI', 12, 'bold')).pack(anchor='w')
        tk.Label(panel, text='启停仅影响教师访问。手动同步将本地已入库题目的变更发送到云端，保留教师账号和题目篮。',
                 fg='#546c66', bg='white').pack(anchor='w', pady=(5, 12))
        actions = tk.Frame(panel, bg='white')
        actions.pack(fill='x')
        def button(title, command, primary=False):
            b = tk.Button(actions, text=title, command=command, bd=0, padx=14, pady=8,
                          cursor='hand2', disabledforeground='#899b95',
                          fg='white' if primary else '#155d50',
                          bg='#116752' if primary else '#e7f1ed',
                          activebackground='#c7e5db')
            b.pack(side='left', padx=(0, 10))
            return b
        self.launch = button('启动云端项目', lambda: self.start('start'), True)
        self.shutdown = button('关闭云端项目', lambda: self.start('stop'))
        self.shutdown.configure(bg='#f9ece8', fg='#993d30', activebackground='#f2d7d0')
        self.status = button('查看运行状态', lambda: self.start('status'))
        self.sync = button('手动同步到云端', lambda: self.start('sync'), True)
        self.audit = button('核对同步', lambda: self.start('audit'))
        actions = tk.Frame(panel, bg='white')
        actions.pack(fill='x', pady=(10, 0))
        self.check = button('检查连接', lambda: self.start('check'))
        self.teacher = button('教师账号', self.account_dialog)
        self.verify = button('验证教师端', lambda: self.start('verify'))
        self.stage = button('上传并校验依赖包', lambda: self.start('stage'))
        self.setup = button('首次配置', self.configure)
        self.controls = (self.launch, self.shutdown, self.status, self.sync, self.audit,
                         self.teacher, self.verify, self.stage, self.setup, self.check)
        if connection.KNOWN.exists():
            self.setup.pack_forget()
        self.update_controls()
        self.log = ScrolledText(panel, bg='#f4f7f6', fg='#22423b', font=('Microsoft YaHei UI', 10),
                                bd=0, padx=12, pady=10, wrap='word', height=8)
        self.log.pack(fill='both', expand=True, pady=(18, 0))
        try:
            self.state.config(text='已配置 · 等待操作')
            self.show('已配置  ' + connection.USER + '@' + connection.address() +
                      '\n点击「查看运行状态」检查教师端。点击「核对同步」只检查数据，不发送变更。')
        except (ValueError, OSError) as exc:
            self.state.config(text='请检查连接配置', fg='#ffc7b7')
            self.show(str(exc) + '\n\n首次授权说明见项目中的 work/cloud-setup/01-Workbench.txt。'
                      '\n核对服务器公钥后，请点击「检查连接」。')
        root.update_idletasks()
        root.minsize(max(740, root.winfo_reqwidth()), max(470, root.winfo_reqheight()))
        root.protocol('WM_DELETE_WINDOW', self.close)

    def update_controls(self):
        configured = connection.KNOWN.is_file()
        for button in self.controls:
            enabled = not self.busy and (configured or button in (self.setup, self.check))
            button.config(state='normal' if enabled else 'disabled')

    def configure(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('首次配置')
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(padx=22, pady=20)
        tk.Label(dialog, text='1. 在阿里云 Workbench 的 root 终端执行授权文件中的命令。').pack(anchor='w')
        def open_file():
            try:
                os.startfile(str(connection.ROOT / 'work/cloud-setup/01-Workbench.txt'))
            except OSError as exc:
                messagebox.showerror('无法打开文件', str(exc), parent=dialog)
        tk.Button(dialog, text='打开授权文件', command=open_file).pack(anchor='w', pady=8)
        tk.Label(dialog, text='2. 输入 ECS 公网 IPv4 地址').pack(anchor='w')
        ip = tk.Entry(dialog, width=68)
        ip.pack(fill='x', pady=(4, 12))
        tk.Label(dialog, text='3. 粘贴 QUIZ_SETUP_OK 下一行的 ssh-ed25519 公钥，切勿粘贴私钥或密码。').pack(anchor='w')
        key = tk.Entry(dialog)
        key.pack(fill='x', pady=(4, 12))
        def save():
            try:
                connection.register(ip.get().strip(), key.get().strip())
            except (OSError, ValueError) as exc:
                messagebox.showerror('未保存', str(exc), parent=dialog)
                return
            dialog.destroy()
            self.setup.pack_forget()
            self.start('check')
        tk.Button(dialog, text='保存并检查连接', command=save, bg='#116752', fg='white',
                  padx=12, pady=6, bd=0).pack(anchor='e')

    def account_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title('云端教师账号')
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(padx=24, pady=20)
        tk.Label(dialog, text='仅管理云端教师账号，不修改本地账号。').pack(anchor='w')
        reset = tk.BooleanVar(dialog, value=False)
        modes = tk.Frame(dialog)
        modes.pack(anchor='w', pady=8)
        for value, text in [(False,'新建教师'), (True,'重置密码')]:
            tk.Radiobutton(modes, variable=reset, value=value, text=text).pack(side='left')
        fields = []
        for label, mask in [('教师账号', ''), ('密码（至少 12 位）', '*'), ('再次输入密码', '*')]:
            tk.Label(dialog, text=label).pack(anchor='w')
            entry = tk.Entry(dialog, width=42, show=mask)
            entry.pack(fill='x', pady=(4, 10))
            fields.append(entry)
        fields[0].focus_set()

        def submit():
            name, password, confirm = (field.get() for field in fields)
            if password != confirm or not 12 <= len(password) <= 256:
                messagebox.showerror('未提交', '请两次输入相同的 12 至 256 位密码。', parent=dialog)
                return
            change = reset.get()
            if change and not messagebox.askyesno('重置密码', f'确认重置 {name} 的云端密码并注销原有登录？', parent=dialog):
                return
            dialog.destroy()
            self.run(lambda: publish.teacher_account(name, password, reset=change),
                     '正在更新教师账号', '账号已更新', '更新失败')

        tk.Button(dialog, text='保存账号', command=submit, bg='#116752', fg='white',
                  padx=12, pady=6, bd=0).pack(anchor='e')

    def show(self, text):
        self.log.config(state='normal')
        self.log.delete('1.0', 'end')
        self.log.insert('end', text)
        self.log.config(state='disabled')

    def close(self):
        if self.busy:
            messagebox.showinfo('任务进行中', '请等本次操作结束后再关闭窗口。', parent=self.root)
        else:
            self.root.destroy()

    def start(self, action):
        if self.busy:
            return
        if action == 'stop' and not messagebox.askyesno(
                '关闭云端项目', '关闭后老师将暂时无法访问题库，正在下载的文件可能中断。\n'
                '云服务器继续运行，自动同步不受影响。确认关闭教师端吗？',
                default='no', parent=self.root):
            return
        task, progress, success, failure = {
            'start': (lambda: publish.teacher_control('start'), '正在启动并检查访问', '启动成功', '启动失败或未确认'),
            'stop': (lambda: publish.teacher_control('stop'), '正在关闭教师端', '关闭成功', '关闭失败或未确认'),
            'status': (lambda: publish.teacher_control('status'), '正在查看运行状态', '查询成功', '运行状态检查失败'),
            'sync': (lambda: publish.manual_sync(lambda msg: self.jobs.put((None, msg, ''))),
                     '正在检查待同步批次', '手动同步成功', '手动同步失败或未确认'),
            'audit': (publish.audit_summary, '正在核对批次与题图', '云端与本地一致', '同步尚未核对通过'),
            'check': (connection.check, '正在检查服务器环境', '连接正常', '检查未通过'),
            'stage': (connection.stage, '正在上传并校验离线包', '已上传，未安装', '上传未确认'),
            'verify': (verify_teacher.verify, '正在云端临时验证教师端', '教师端测试通过', '教师端验证未通过')
        }[action]
        self.run(task, progress, success, failure)

    def run(self, task, progress, success, failure):
        self.busy = True
        self.update_controls()
        self.state.config(text=progress, fg='#d2ede3')
        self.show(progress + '，请保持窗口打开。')

        def worker():
            try:
                result = task()
                self.jobs.put((True, success, result))
            except Exception as exc:
                self.jobs.put((False, failure, str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(100, self.poll)

    def poll(self):
        try:
            ok, label, result = self.jobs.get_nowait()
        except queue.Empty:
            self.root.after(100, self.poll)
            return
        if ok is None:
            self.state.config(text=label)
            self.show(label + '，请保持窗口打开。')
            self.root.after(100, self.poll)
            return
        self.busy = False
        self.update_controls()
        self.state.config(text=label, fg='#d2ede3' if ok else '#ffc7b7')
        self.show(label + '\n\n' + result)


if __name__ == '__main__':
    root = tk.Tk()
    Window(root)
    root.mainloop()
