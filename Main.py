# Copyright (c) 2026 xiepeng. All rights reserved.
#
# SPDX-License-Identifier: MIT

"""AutoGui 统一入口：交互菜单或 CLI 直传，功能与参数模板动态发现自 Scripts/ 各脚本的 argparse 定义。"""

import argparse
import importlib.util
import os
import shlex
import subprocess
import sys

# 常量来自 Include 数据层（__all__ 白名单限定，import * 不引入多余内容）
from Include.Base import *  # noqa: F403
# 导入整个 Library
from Library.Base import *  # noqa: F403
from Library.Runner import *  # noqa: F403

# 功能发现的脚本集合：每个脚本必须导出 ArgParseInit(parser) 构建其 argparse 定义
# （参数模板、功能描述均由该定义动态提取，加参数/加脚本零同步）
_SCRIPTS = ('KeyPress', 'MouseClick', 'Recorder')

# 功能模板表（由 main() 调 BuildFunctions() 动态构建；None 表示尚未构建）
_FUNCTIONS: dict | None = None

def ScriptPath(script: str) -> str:
  """Scripts/ 下脚本的绝对路径"""
  return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'Scripts', script)

def LoadScriptModule(script: str):
  """加载 Scripts/ 下脚本为模块（spec_from_file_location 隔离执行，不污染 sys.modules，
  也不触发脚本的 __main__ 入口）。frozen 模式下 Scripts/ 已作为数据文件打包，同样可加载。"""
  spec = importlib.util.spec_from_file_location(script, ScriptPath(f'{script}.py'))
  if spec is None or spec.loader is None:
    raise ImportError(f'Cannot load script module: {script}')
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod

def ActionKind(action) -> type:
  """从 argparse action 判定引导参数类型（bool 开关 / int / float / str）"""
  if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
    return bool
  if action.type is int:
    return int
  if action.type is float:
    return float
  return str

def ExtractArgs(parser: argparse.ArgumentParser) -> list:
  """从 argparse 定义提取引导参数模板（flag, label, default, kind, required）；
  -h/-v 不参与引导；子命令由 BuildFunctions 递归展开。"""
  args = []
  for action in parser._actions:
    if isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
      continue
    args.append({
      'flag': action.option_strings[0] if action.option_strings else None,
      'label': action.help,
      'default': action.default,
      'kind': ActionKind(action),
      'required': bool(action.required),
      'dest': action.dest,
    })
  return args

def ModuleDesc(mod, parser: argparse.ArgumentParser) -> str:
  """脚本模块 docstring 首行作为功能描述；缺失时退回 argparse description"""
  doc = (mod.__doc__ or '').strip().splitlines()
  return doc[0] if doc else (parser.description or mod.__name__)

def ScriptCheck(mod, script: str):
  """脚本业务校验函数（ArgCheck{脚本名} 约定；缺失时兜底取首个 ArgCheck* 属性；都没有则 None）"""
  check = getattr(mod, f'ArgCheck{script}', None)
  if check is None:
    for attr in dir(mod):
      if attr.startswith('ArgCheck'):
        check = getattr(mod, attr)
        break
  return check

def BuildFunctions() -> dict:
  """动态扫描 Scripts/：无子命令的脚本 = 一个功能；有子命令（Recorder）按子命令展开。
  参数模板、默认值、功能描述全部来自各脚本的 ArgParseInit 定义（单一来源）。"""
  funcs = {}
  for script in _SCRIPTS:
    mod = LoadScriptModule(script)
    parser = mod.ArgParseInit(None)
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
      # usage 行带功能名，与子命令格式一致
      parser.prog = f'{parser.prog} {script.lower()}'
      funcs[script.lower()] = {
        'name': script.lower(),
        'script': f'{script}.py',
        'desc': ModuleDesc(mod, parser),
        'prefix': [],
        'args': ExtractArgs(parser),
        'parser': parser,
        'check': ScriptCheck(mod, script),
      }
    else:
      for sub in subs:
        # 子命令 help 存在 _choices_actions 条目（主 help 显示用），子 parser 自身无 .help
        for entry in sub._choices_actions:
          name = entry.dest
          funcs[name] = {
            'script': f'{script}.py',
            'desc': entry.help or name,
            'prefix': [name],
            'args': ExtractArgs(sub.choices[name]),
            'parser': sub.choices[name],
            'check': ScriptCheck(mod, script),
          }
  return funcs

def ParsePrompt(kind: type, raw: str, default):
  """把用户输入解析为参数值：空输入取默认；bool 接受 y/yes/n/no；非法数值返回 None 由调用方重试"""
  if raw == '':
    return default
  if kind is bool:
    low = raw.strip().lower()
    if low in ('y', 'yes'):
      return True
    if low in ('n', 'no'):
      return False
    return None
  try:
    return kind(raw)
  except ValueError:
    return None

def StripLeadingJunk(argv: list[str], spec: dict) -> list[str]:
  """去掉粘贴串开头的程序名 / 功能名（如 'Main.py keypress'）：usage 行长这样，
  用户整行照抄即可；前缀识别集合 = 功能名 + 常见程序名（python / Main.py / 本程序名）"""
  junk = {'python', 'Main.py', os.path.basename(sys.argv[0])}
  if spec['prefix']:
    junk.add(spec['prefix'][0])
  name = spec.get('name')
  if name:
    junk.add(name)
  while argv and argv[0] in junk:
    argv.pop(0)
  return argv

def TryPasteArgs(spec: dict, raw: str) -> list[str] | None:
  """校验一次粘贴的 CLI 风格参数串（复用脚本 argparse 定义 + ArgCheck* 业务校验，单一来源）：
  成功返回 argv（不含子命令前缀，由 RunFunction 统一加）；失败返回 None。
  缺必填参数、非法参数、业务校验拒绝（ValueError）或触发 -h 帮助（SystemExit）都视为失败，
  由调用方回退引导式。"""
  argv = shlex.split(raw)
  argv = StripLeadingJunk(argv, spec)
  try:
    args_ns = spec['parser'].parse_args(argv)
    if spec['prefix']:
      args_ns.command = spec['prefix'][0]
    check = spec.get('check')
    if check is not None:
      check(args_ns)
  except SystemExit:
    # argparse 层错误（缺必填/非法值/未识别）已自行打印 usage 与错误详情
    return None
  except ValueError as e:
    # 业务校验错误（如预设文件不存在、互斥冲突）：透出真实原因，不笼统吞掉
    print(f'参数串校验失败: {e}')
    return None
  return argv

def ValidateArgs(spec: dict, values: dict) -> str | None:
  """用已收集参数值构造 Namespace 跑业务校验（ArgCheck*，单一来源）：
  未提供的参数由调用方以默认值填入 values；子命令场景补 command 字段（ArgCheck* 需要）。
  返回冲突描述（str），通过返回 None。供引导式输入的增量与收尾校验复用。"""
  check = spec.get('check')
  if check is None:
    return None
  ns = argparse.Namespace(**values)
  if spec['prefix']:
    ns.command = spec['prefix'][0]
  try:
    check(ns)
  except ValueError as e:
    return str(e)
  return None

def AskArgs(spec: dict) -> list[str] | None:
  """按 argparse 提取的模板引导式询问参数，组装成脚本 argv；支持一次粘贴 CLI 参数串跳过逐项询问。
  每项输入后以「当前值+其余默认值」增量跑 ArgCheck* 业务校验（互斥等冲突当场重输）；
  全部输入完再做一次全量校验；仍冲突则放弃本次任务（返回 None，由调用方回菜单）。"""
  # 先打印 usage：参数写法一目了然
  print(spec['parser'].format_usage())
  # 快捷路径：粘贴参数串（复用脚本 argparse 校验，失败回退引导式）
  raw = input('粘贴参数串；直接回车进入引导式: ').strip()
  while raw:
    argv = TryPasteArgs(spec, raw)
    if argv is not None:
      return argv
    raw = input('重新粘贴参数串，或直接回车进入引导式逐项询问: ').strip()
  argv = []
  # 已收集值（dest → value），初始取默认；增量与收尾校验共用
  current = {a['dest']: a['default'] for a in spec['args']}
  for a in spec['args']:
    flag, label, default, kind, required = a['flag'], a['label'], a['default'], a['kind'], a['required']
    # 必填项（required=True，如 -r）：留空须重输；可选项留空取默认
    mustInput = required
    # 本参数重输循环：单项非法或增量冲突都留在本参数重输
    while True:
      # 单项合法性重试
      while True:
        name = flag if flag is not None else 'file'
        head = ' '.join([name] + ([label] if label else []))
        if mustInput and '（必填）' not in label:
          head += '（必填）'
        if kind is bool:
          # 开关选项：提示参数格式与默认值，避免用户猜输入格式
          head += f' [{"Y/n" if default else "y/N"}]'
        raw = input(f'{head}: ').strip()
        if mustInput and raw == '':
          print('必填项，请重新输入')
          continue
        value = ParsePrompt(kind, raw, default)
        if raw != '' and value is None:
          print('非法输入, 请重新输入')
          continue
        break
      # 接受本次输入（含留空取默认）即写回 current：冲突后重输留空才能消除旧值
      current[a['dest']] = value
      if value is None:
        break  # 留空取默认，进入下一参数
      # 增量校验：刚输入的参数可能触发互斥/范围等跨参数约束，当场用当前值+其余默认值校验
      err = ValidateArgs(spec, current)
      if err is not None:
        print(f'参数冲突: {err}, 请留空跳过')
        continue  # 重输当前参数（留空取默认可消除冲突）
      break  # 校验通过，进入下一参数
    if value is None:
      continue
    if kind is bool:
      if value:
        argv.append(flag)
      continue
    if flag is None:
      argv.append(str(value))
    else:
      argv.append(flag)
      argv.append(str(value))
  # 收尾全量校验：覆盖「必须至少选一个」等增量阶段无法触发的约束，冲突在执行前于本进程提示
  err = ValidateArgs(spec, current)
  if err is not None:
    print(f'参数校验失败: {err}')
    return None
  return argv

def RunScriptInProcess(spec: dict, args: list[str]) -> int:
  """frozen（PyInstaller onefile）模式下无独立解释器，于当前进程运行 Scripts 脚本。

  runpy 以 run_name='__main__' 运行，保留脚本的 __main__ 入口语义；argparse 读 sys.argv，
  需临时替换为脚本视角的 argv。
  """
  import runpy
  script = ScriptPath(spec['script'])
  saved_argv = sys.argv
  sys.argv = [script, *spec['prefix'], *args]
  try:
    runpy.run_path(script, run_name='__main__')
    return EXIT_OK
  except SystemExit as e:
    return e.code if isinstance(e.code, int) else EXIT_FAILED
  except OSError as e:
    print(f'Error: {e}')
    return EXIT_FAILED
  finally:
    sys.argv = saved_argv

def RunFunction(name: str, args: list[str]) -> int:
  """执行功能"""
  assert _FUNCTIONS is not None  # main() 已调 BuildFunctions()
  spec = _FUNCTIONS[name]
  command = [sys.executable, ScriptPath(spec['script']), *spec['prefix'], *args]
  if getattr(sys, 'frozen', False):
    # PyInstaller 单文件打包后 sys.executable 即本程序，子进程方案失效，改为进程内运行
    return RunScriptInProcess(spec, args)
  # 由GuardMain统一管理
  return subprocess.run(command).returncode

def PrintFunctions() -> None:
  """打印功能列表"""
  assert _FUNCTIONS is not None  # main() 已调 BuildFunctions()
  print('功能列表:')
  for i, (name, spec) in enumerate(_FUNCTIONS.items(), 1):
    print(f'  {i}. {name:<10} {spec["desc"]}')

def MenuLoop() -> int:
  """交互菜单：选功能 → 引导填参 → 打印执行摘要 → 子进程执行 → 任务结束（真结束/自然结束/放弃）后回到菜单"""
  assert _FUNCTIONS is not None  # main() 已调 BuildFunctions()
  print(f'AutoGui Main v{VERSION} — 支持子进程无限循环 + 开始/暂停/结束三态热键')
  while True:
    print()
    PrintFunctions()
    print('  0. 退出')
    try:
      choice = input(f'选择功能 (1-{len(_FUNCTIONS)}, 0 退出): ').strip()
    except EOFError:  # 管道输入耗尽（如 echo ... | python Main.py）
      print()
      break
    if choice.lower() in ('0', 'q', 'quit', 'exit'):
      break
    try:
      idx = int(choice)
    except ValueError:
      idx = 0
    if not 1 <= idx <= len(_FUNCTIONS):
      print(f'无效选择，请输入功能序号')
      continue
    name = list(_FUNCTIONS.keys())[idx - 1]
    try:
      args = AskArgs(_FUNCTIONS[name])
    except EOFError:  # 参数询问阶段输入耗尽，放弃本次任务并结束
      print()
      break
    if args is None:  # 收尾全量校验失败：放弃本次任务回菜单
      print('参数校验失败，已放弃本次任务，返回菜单。')
      continue
    print()
    print(f'执行功能: {name}' + (f' {" ".join(args)}' if args else ''))
    ret = RunFunction(name, args)
    if ret != 0:
      print(f'（任务退出码 {ret}）')
  return EXIT_OK

def main() -> int:
  """无参数进交互菜单；首参数为功能名则直传剩余参数（CLI 模式，可供脚本/批处理调用）"""
  global _FUNCTIONS
  argv = sys.argv[1:]
  if argv and argv[0] in ('-v', '--version'):
    print(f'AutoGui {VERSION}')
    return EXIT_OK
  _FUNCTIONS = BuildFunctions()
  if not argv:
    return MenuLoop()
  if argv[0] in ('-h', '--help'):
    print('用法: python Main.py [功能] [脚本参数...]   （无参数时进入交互菜单）')
    print('  -v/--version  打印版本号')
    PrintFunctions()
    return EXIT_OK
  name = argv[0]
  if name not in _FUNCTIONS:
    print(f'非法参数: {name}')
    PrintFunctions()
    return EXIT_INVALID_ARGS
  return RunFunction(name, argv[1:])

if __name__ == '__main__':
  sys.exit(GuardMain(main))
