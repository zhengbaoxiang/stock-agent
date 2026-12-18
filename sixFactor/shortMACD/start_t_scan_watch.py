# -*- coding: utf-8 -*-
"""
日内 T 实时扫描 · 常驻启动器（Windows）

后台拉起 `t_realtime_scan.py --watch`，用 pythonw.exe 静默运行，
日志写到 stock-agent/_realtime/ 。

用法:
  python start_t_scan_watch.py            # 启动（若已在跑则跳过）
  python start_t_scan_watch.py --stop     # 停止
  python start_t_scan_watch.py --status   # 查看状态
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOG_DIR = os.path.join(ROOT, 'stock-agent', '_realtime')
PID_FILE = os.path.join(LOG_DIR, 'watch.pid')
PY312 = r'C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe'
PY312W = r'C:\Users\Administrator\AppData\Local\Programs\Python\Python312\pythonw.exe'
CODES = '601138,002050,002129,09992'


def read_pid():
    if not os.path.exists(PID_FILE):
        return None
    try:
        with open(PID_FILE, encoding='utf-8') as f:
            return int(f.read().strip())
    except Exception:
        return None


def is_running(pid):
    if not pid:
        return False
    try:
        # 🔴 tasklist 输出是 GBK，强制用 errors='ignore' 避免解码异常
        out = subprocess.run(['tasklist', '/FI', 'PID eq %d' % pid],
                             capture_output=True, text=True, encoding='gbk',
                             errors='ignore', timeout=10).stdout
        return str(pid) in out
    except Exception:
        # 退化：用 tasklist 全量比对
        try:
            out = subprocess.run(['tasklist'], capture_output=True, text=True,
                                 encoding='gbk', errors='ignore', timeout=10).stdout
            for line in out.splitlines():
                if str(pid) in line:
                    return True
        except Exception:
            pass
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--stop', action='store_true')
    ap.add_argument('--status', action='store_true')
    ap.add_argument('--interval', type=int, default=60)
    ap.add_argument('--codes', default=CODES)
    ap.add_argument('--schtasks', action='store_true',
                    help='用 Windows 计划任务注册（最可靠，不受会话/控制台影响）')
    ap.add_argument('--unschtasks', action='store_true',
                    help='注销 Windows 计划任务')
    a = ap.parse_args()

    os.makedirs(LOG_DIR, exist_ok=True)

    # —— Windows 计划任务模式（推荐）——
    if a.schtasks or a.unschtasks:
        task_name = 'WorkBuddy_T_RealtimeScan'
        script = os.path.join(HERE, 't_realtime_scan.py')
        if a.unschtasks:
            subprocess.run(['schtasks', '/Delete', '/TN', task_name, '/F'],
                           capture_output=True, text=True,
                           encoding='gbk', errors='ignore')
            print('✓ 已注销计划任务 %s' % task_name)
            return
        # 每分钟跑一次单次扫描（计划任务最小粒度 1 分钟）
        cmdline = ('cmd /c cd /d "%s" && "%s" "%s" --codes %s'
                   % (HERE, PY312, script, a.codes))
        r = subprocess.run(
            ['schtasks', '/Create', '/TN', task_name, '/TR', cmdline,
             '/SC', 'MINUTE', '/MO', '1', '/F'],
            capture_output=True, text=True, encoding='gbk', errors='ignore')
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode == 0:
            subprocess.run(['schtasks', '/Run', '/TN', task_name],
                           capture_output=True, text=True,
                           encoding='gbk', errors='ignore')
            print('✓ 已注册 Windows 计划任务：%s（每 1 分钟）' % task_name)
            print('  命令: %s' % cmdline)
            print('  日志: %s' % os.path.join(LOG_DIR, 'T扫描日志-%s.txt'
                                             % time.strftime('%Y-%m-%d')))
        return

    if a.status:
        pid = read_pid()
        print('PID 文件: %s → %s' % (PID_FILE, pid))
        print('进程状态: %s' % ('运行中' if is_running(pid) else '未运行'))
        log = os.path.join(LOG_DIR, 'watch_stdout.log')
        if os.path.exists(log):
            print('--- stdout 末尾 20 行 ---')
            with open(log, encoding='utf-8', errors='ignore') as f:
                lines = f.readlines()
            for l in lines[-20:]:
                print(l.rstrip())
        return

    if a.stop:
        pid = read_pid()
        if pid and is_running(pid):
            subprocess.run(['taskkill', '/PID', str(pid), '/F'],
                           capture_output=True, text=True)
            print('✓ 已停止 PID %d' % pid)
        else:
            print('未在运行')
        if os.path.exists(PID_FILE):
            os.remove(PID_FILE)
        return

    pid = read_pid()
    if is_running(pid):
        print('已在运行 (PID %d)，不重复启动' % pid)
        return

    script = os.path.join(HERE, 't_realtime_scan.py')
    cmd = [PY312, script, '--watch', '--codes', a.codes,
           '--interval', str(a.interval)]
    stdout_path = os.path.join(LOG_DIR, 'watch_stdout.log')
    # 🔴 关键：不能只靠 DETACHED_PROCESS —— 实测会收到 CTRL_CLOSE_EVENT 触发
    #    KeyboardInterrupt（stdout 出现「Ctrl+C 退出」），进程随即被杀。
    #    对策：① 屏蔽 SIGINT/SIGBREAK ② 用 CREATE_NEW_PROCESS_GROUP 隔离控制台事件
    #    ③ 真正兜底 = Windows 计划任务 schtasks（见 --schtasks 参数）
    flags = (getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
             | getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    with open(stdout_path, 'a', encoding='utf-8') as fo:
        p = subprocess.Popen(cmd, stdout=fo, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, cwd=HERE, creationflags=flags)
    with open(PID_FILE, 'w', encoding='utf-8') as f:
        f.write(str(p.pid))
    print('✓ 实时扫描已启动')
    print('  PID    : %d' % p.pid)
    print('  票     : %s' % a.codes)
    print('  间隔   : %d 秒' % a.interval)
    print('  日志   : %s' % os.path.join(LOG_DIR, 'T扫描日志-%s.txt'
                                          % time.strftime('%Y-%m-%d')))
    print('  提醒   : %s' % os.path.join(LOG_DIR, '卖出信号提醒.txt'))
    print('  停止   : python start_t_scan_watch.py --stop')


if __name__ == '__main__':
    main()
