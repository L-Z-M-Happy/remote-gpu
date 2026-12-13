<div align="center">

# rgpu

### 代码留在本地，GPU 任务放到远端。

一个通用的 **Agent Skill**：让 Claude Code、Codex、Cursor、Gemini CLI 或
OpenCode 变成你的远程 GPU 操作员——短 SSH 命令、可断线的
**tmux / Slurm / Kubernetes** 任务、只同步代码、日志随时可读。

<p align="center">
  <img src="assets/banner.svg" alt="rgpu — 代码留在本地，GPU 任务放到远端" width="100%">
</p>

[![CI](https://github.com/L-Z-M-Happy/remote-gpu/actions/workflows/ci.yml/badge.svg)](https://github.com/L-Z-M-Happy/remote-gpu/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-2ea44f.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/)
[![Agent Skills](https://img.shields.io/badge/Agent%20Skills-SKILL.md-6f42c1.svg)](https://agentskills.io)

[安装](#安装) · [工作方式](#工作方式) · [命令](#命令) · [English](README.md)

</div>

---

## 解决什么问题

代码和编辑器在笔记本上，GPU 在另一台 Linux 服务器上。常见做法是一堆
`scp`、`ssh`、`nohup`、`tmux`、`tail -f`，而 agent 每执行一条命令就忘记
当前目录。

`rgpu` 是一条小而明确的桥：

- **代码留在本地**，需要时推送；
- **数据集和 checkpoint 留在远端**；
- 每条命令都是**一次短 SSH**，环境显式声明；
- 长任务交给 **tmux、Slurm 或 Kubernetes**，不依赖笔记本；
- 环境、选卡、输出目录由**项目自己决定**。

## 使用效果

```text
你：   "把这个项目放到 gpu2 的 /data/work，然后用 0 号卡训练。"

Agent: rgpu host test gpu2              ✓ 免密可用
       rgpu setup --remote-root /data/work
       rgpu push                        ✓ 42 个文件，tar over ssh
       rgpu job --name exp1 --scheduler tmux --gpu 0 -- "python train.py"
       rgpu logs exp1 --follow --timeout 120
       ... 12 分钟后：__RGP_EXIT__ 0
       rgpu pull outputs/exp1 --manifest --yes
```

## 和普通远程流程的区别

| | 普通做法 | 使用 `rgpu` |
|---|---|---|
| Shell 状态 | 每次 `ssh` 都从零开始 | 每条命令自包含；`env_setup` 显式激活环境 |
| 长任务 | `nohup` + 祈祷 | tmux、`sbatch` 或 Kubernetes Job |
| 代码同步 | `scp -r` 全部 | 只推代码、`.rgpuignore`、tar 或 rsync |
| 断线 | 任务随笔记本一起死 | 调度器继续跑，重连只是下一次短 SSH |
| 项目语义 | 被工具写死 | conda/uv/venv、选卡、输出布局都归你 |
| Agent 集成 | 复制粘贴命令 | 标准 `SKILL.md`，agent 自动加载 |

## 工作方式

```mermaid
flowchart LR
    A["你的 Agent<br/>Claude Code · Codex · Cursor · OpenCode"] --> B["rgpu CLI"]
    B --> C["本地项目<br/>代码的唯一来源"]

    B <-->|"每条命令一次短 SSH"| D["远端 Linux 服务器"]

    subgraph R["远端项目"]
        E["source/<br/>同步的代码"] --- F["data/<br/>数据集"]
        E --- G["logs/&lt;job&gt;.log"]
        H["tmux / sbatch / k8s"] --> G
    end

    D --- R
```

只固定三个顶层目录，下面的结构完全由项目决定：

```text
<remote_root>/<project>/
├── source/              # 同步的代码；shell 和任务的 cwd
├── data/                # 数据集，只存在远端
├── logs/<job>.log       # stdout/stderr + __RGP_EXIT__
├── .rgpu/jobs/<job>.sh  # 隐藏的任务 wrapper
└── .rgpu-remote.json    # marker：一个本地根目录 ↔ 一个远端目录
```

## 安装

### 方式一：通用 skills CLI

需要 Node.js 22.20+。

```bash
npx skills add L-Z-M-Happy/remote-gpu
```

它会自动识别本机安装的 agent，把 skill 放进对应目录。

### 方式二：克隆后安装

需要 Python 3.9+。

```bash
git clone https://github.com/L-Z-M-Happy/remote-gpu.git
cd remote-gpu

python install.py --global            # 自动检测已安装的 agent
python install.py --global --agent all
python install.py --project .         # 只安装到当前项目
python install.py --global --dry-run  # 只查看会做什么
```

### 方式三：手动复制

```bash
# Codex、Cursor、Gemini CLI、OpenCode、GitHub Copilot
cp -r skills/remote-gpu ~/.agents/skills/remote-gpu

# Claude Code
cp -r skills/remote-gpu ~/.claude/skills/remote-gpu
```

安装后如果 agent 没有立即发现 skill，重启一次。

## 快速开始

让 agent 使用这个 skill，或自己运行 CLI：

```powershell
$R = "<skill-dir>/scripts/rgpu.py"

# 1. 选一台服务器（不写死任何主机）
python $R host list
python $R host test gpu2
python $R use gpu2
python $R setup --host gpu2 --remote-root /data/work --yes --gitignore

# 2. 检查主机和调度器
python $R status
python $R doctor
python $R ensure

# 3. 推代码、跑任务
python $R push
python $R job --name exp1 --scheduler tmux --gpu 0 -- "python train.py --config configs/exp1.yaml"

# 4. 看日志、拉产物、校验
python $R jobs
python $R logs exp1 --follow --timeout 120
python $R pull outputs/exp1 --manifest --yes
python $R verify outputs/exp1 --local-path .rgpu/artifacts/exp1
```

如果还没有配置免密：

```powershell
# 在 agent 的私密输入里设置 RGPU_PASSWORD，
# 或者在终端运行，让 rgpu 用 getpass 提示输入。
# 新主机的 host key 必须显式接受。
python $R host add --alias gpu2 --hostname 203.0.113.10 --port 22 `
  --user root --remote-root /data/work --accept-new-host-key
```

`host add` 会先扫描 host key、打印 SHA256 指纹，再安装密钥、写入带 marker
的 `~/.ssh/config`，最后测试免密。密码不会保存，也不会在 host key 被接受
之前发送。

## 命令

| 命令 | 作用 |
|---|---|
| `rgpu host list` | 列出手动注册的主机和 `~/.ssh/config` 主机 |
| `rgpu host test <alias>` | 测试单台主机的免密 SSH |
| `rgpu host add ...` | 注册主机；可用密码安装密钥 |
| `rgpu use <alias>` | 为当前项目选择主机 |
| `rgpu setup` | 写入 `.rgpu/config.json`（host、remote root、transport、scheduler） |
| `rgpu status` | 显示主机、SSH 和调度器状态 |
| `rgpu doctor` | 报告本地/远端工具、GPU、磁盘和三个顶层目录 |
| `rgpu ensure` | 创建同名远端项目目录 |
| `rgpu push` | 把代码同步到 `source/`（tar 或 rsync） |
| `rgpu run "cmd"` | 一次短 SSH 命令，带 `env_setup` |
| `rgpu job --name x -- "cmd"` | 在 tmux、sbatch 或 k8s 上跑长任务 |
| `rgpu job --name x --script run.sh` | 在调度器上运行项目脚本 |
| `rgpu jobs` / `rgpu logs x` | 查看任务 / 读取或跟随日志 |
| `rgpu stop x` / `rgpu attach x` | 停止任务 / 打印手动 attach 命令 |
| `rgpu pull <path>` / `rgpu verify <path>` | 拉取产物 / 校验大小和 sha256 |
| `rgpu manifest <path>` | 生成远端 path/size/sha256 manifest |
| `rgpu preflight` | 运行 doctor 检查，可选 smoke 任务 |

`rgpu job --gpu 0`（或 `0,1`）在 tmux 下设置 `CUDA_VISIBLE_DEVICES`，在
Slurm 下加 `--gres=gpu:<count>`，在 Kubernetes 下设置 `nvidia.com/gpu`。
它不会替你挑卡，先看 `nvidia-smi` 再决定。

## 调度器

| 调度器 | 适用场景 | 运行方式 |
|---|---|---|
| `tmux` | 普通 Linux GPU 服务器 | `tmux new-session -d`，日志 + `__RGP_EXIT__` |
| `sbatch` | Slurm 集群 | `sbatch --parsable`、`sacct`/`squeue`、`scancel` |
| `k8s` | Kubernetes 集群 | 本地 `kubectl apply` 一个 `batch/v1` Job |

`auto` 优先 `sbatch`，其次 `tmux`。Kubernetes 必须显式选择，因为需要
`--image` 和 `--pvc`。

## 项目语义由你决定

`rgpu` 刻意不假设框架、环境管理器、GPU 厂商、调度器或输出布局。

| 工具不决定 | 你来决定 |
|---|---|
| conda / uv / venv / docker | 把激活写进 `env_setup` 或 `--script` |
| 哪张卡空闲 | 读 `nvidia-smi`，再传 `--gpu` |
| checkpoint 放哪 | `outputs/`、`runs/`、`checkpoints/` 都行 |
| checkpoint 是否有效 | 自己跑 `torch.load` 或验证脚本 |
| 数据集怎么下载 | `hf`、`git`、`curl` 或项目脚本 |
| 调度器 | `tmux`、`sbatch`、`k8s` 或 `auto` |

## 支持的 agent

| Agent | 项目目录 | 用户目录 |
|---|---|---|
| Claude Code | `.claude/skills/` | `~/.claude/skills/` |
| Codex | `.agents/skills/` | `~/.agents/skills/` |
| Cursor | `.agents/skills/` 或 `.cursor/skills/` | `~/.cursor/skills/` |
| Gemini CLI | `.agents/skills/` 或 `.gemini/skills/` | `~/.gemini/skills/` |
| OpenCode | `.agents/skills/`、`.claude/skills/`、`.opencode/skills/` | `~/.config/opencode/skills/` |
| GitHub Copilot | `.github/skills/` 或 `.agents/skills/` | `~/.copilot/skills/` |

`npx skills add` 和 `install.py --agent auto` 会自动处理这些路径。

## 安全

- SSH 密码只用于**一次性安装密钥**，来自 `RGPU_PASSWORD` 或交互式
  `getpass`，不会写入注册表、日志或聊天记录。
- 新主机的 host key 先用 `ssh-keyscan` 扫描，必须显式接受
  （`--trust-host-key <sha256>` 或 `--accept-new-host-key`）；接受之前不会
  发送密码。
- 项目级 `.rgpu/config.json` 可以设置 `env_setup`，但**不能**设置
  `ssh_args`/`ssh_extra_args`；克隆下来的仓库无法注入 `ProxyCommand`。
- `data/`、`logs/`、`.git/`、`.rgpu/`、虚拟环境、缓存、`.env*`、`*.pem`、
  `*.key` 默认不会推送。
- 数据集/tracker token 放在服务器侧 `chmod 600` 文件里，通过私密提示输入；
  不要把 token 粘进命令或 job 名称。
- `stop`、`push --prune`、`--force` 覆盖、删除远端文件、大文件拉取都会要求
  确认。
- skill 执行的是 agent 写出的命令；在共享机器上运行前请先检查。

## 常见问题

**必须用 NVIDIA / CUDA / PyTorch 吗？**
不用。只有存在 `nvidia-smi` 时 `doctor` 才报告 GPU；`--gpu` 是可选的，
只设置调度器的设备请求。纯 CPU 和 AMD 主机也能用。

**有持久 shell 吗？**
没有。每条 `rgpu run` 都是一次短 SSH。把激活写进 `env_setup` 或命令/脚本。
这是刻意的：断线不会留下一个带着旧状态的隐藏 shell。

**支持 Slurm 和 Kubernetes 吗？**
支持。`--scheduler sbatch` 提交 batch 脚本，用 `sacct`/`squeue`/`scancel`
管理；`--scheduler k8s` 用本地 `kubectl` 创建 `batch/v1` Job。

**Windows 能用吗？**
能。Windows 用 tar over SSH；Linux/macOS/WSL 优先用 rsync。

**可以管理多台服务器吗？**
可以。主机存在全局注册表，每个项目用 `rgpu use <alias>` 或
`.rgpu/config.json` 选择。

**数据集放在哪？**
远端项目的 `data/`。默认不会推送或拉取。

**和 `remote-gpu-trainer` 有什么区别？**
那个项目面向租用/云 GPU 的完整实验生命周期，包括计费、spot、销毁和科学
验证；`rgpu` 是你已有服务器的控制面：短 SSH、同步、调度器任务、日志和
产物 custody。

**不通过 agent，能单独用 CLI 吗？**
可以。`scripts/rgpu.py` 是独立的 Python CLI，不强制依赖第三方包。

## 开发

```bash
python -m py_compile skills/remote-gpu/scripts/*.py
python -m unittest discover -s tests
python install.py --global --dry-run
```

手工回归场景在
[`skills/remote-gpu/evals/cases.md`](skills/remote-gpu/evals/cases.md)。

## 致谢

- Agent Skill 格式遵循开放的 [Agent Skills](https://agentskills.io) 标准和
  [`skills`](https://github.com/vercel-labs/skills) CLI。
- 断点续训、smoke test、产物校验的思路受
  [Hanyuyuan6/remote-gpu-trainer](https://github.com/Hanyuyuan6/remote-gpu-trainer)
  （MIT）启发。

## License

MIT，见 [LICENSE](LICENSE)。
