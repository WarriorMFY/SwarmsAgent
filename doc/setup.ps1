<#
.SYNOPSIS
    Swarms 一键环境搭建（Windows / PowerShell 5.1+）

.DESCRIPTION
    1. 检查 Python >= 3.10
    2. 创建 .venv 虚拟环境
    3. 安装 swarms[fast]（含 routehub + rustworkx）
    4. 生成 doc\.env 与 agent_workspace/
    5. 运行 swarms setup-check + 离线自检（不消耗 token）

.PARAMETER Provider
    要写入 .env 的提供商：openai / anthropic / groq / deepseek

.PARAMETER ApiKey
    对应的 API Key。不传时依次尝试进程环境变量、用户环境变量，都没有则保留 .env 中的空占位。

.EXAMPLE
    doc\setup.ps1 -ApiKey sk-xxxx

.EXAMPLE
    doc\setup.ps1                    # 已有 doc\.env 时只做安装与诊断

.EXAMPLE
    doc\setup.ps1 -CheckOnly         # 跳过安装，只跑诊断和离线自检
#>
[CmdletBinding()]
param(
    [ValidateSet('openai', 'anthropic', 'groq', 'deepseek')]
    [string]$Provider = 'openai',
    [string]$ApiKey = '',
    [switch]$NoFast,
    [switch]$SkipInstall,
    [switch]$CheckOnly,
    [switch]$RunDemo
)

$ErrorActionPreference = 'Stop'
# 本脚本位于 doc\，workspace 根是它的上一级
# 布局：.venv / projects/<项目> / doc（配置与引导脚本）/ AGENTS.md
$DocDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WorkspaceRoot = Split-Path -Parent $DocDir
$ProjectDir = Join-Path $WorkspaceRoot 'projects\swarmlab'
Set-Location $WorkspaceRoot

# swarms CLI 用 rich 输出 emoji，Windows 控制台默认 GBK 会直接抛 UnicodeEncodeError
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Write-Step { param([string]$Text) Write-Host "`n=== $Text ===" -ForegroundColor Cyan }
function Write-Ok { param([string]$Text) Write-Host "  [OK] $Text" -ForegroundColor Green }
function Write-Note { param([string]$Text) Write-Host "  [--] $Text" -ForegroundColor DarkGray }
function Write-Alert { param([string]$Text) Write-Host "  [!!] $Text" -ForegroundColor Yellow }

function Set-FileUtf8NoBom {
    param([string]$Path, [string]$Content)
    # PS 5.1 的 Set-Content -Encoding UTF8 会写 BOM，python-dotenv 会把首个键读成 "\ufeffKEY"
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8)
}

if ($CheckOnly) { $SkipInstall = $true }

$envTemplate = @'
# ============================================================
# Swarms 环境配置（Swarms 会自动加载本文件，无需 load_dotenv()）
# 至少填写一个提供商的 Key，其余留空即可
# ============================================================

# --- LLM 提供商（任选其一或多项）---
OPENAI_API_KEY=""
ANTHROPIC_API_KEY=""
GROQ_API_KEY=""
DEEPSEEK_API_KEY=""

# 注意：swarms 18 由 routehub 统一路由，提供商由模型名前缀决定：
#   deepseek-*  -> DEEPSEEK_API_KEY（自动使用 https://api.deepseek.com/v1）
#   无前缀模型名 -> OPENAI_API_KEY
# 换言之 OPENAI_BASE_URL 只对 openai 提供商生效，换成 DeepSeek 时请改 SWARMS_MODEL 与 DEEPSEEK_API_KEY。

# --- Swarms 运行时 ---
WORKSPACE_DIR="agent_workspace"

# --- 本项目的默认模型（被 examples/ 与 swarmlab/ 读取，可随时切换）---
SWARMS_MODEL="deepseek-flash"
SWARMS_MODEL_LIGHT="deepseek-flash"
SWARMS_JUDGE_MODEL="deepseek-v4-pro"
SWARMS_TEMPERATURE="0"
SWARMS_MAX_TOKENS_PER_TASK="30000"
'@

# ── 1. Python ────────────────────────────────────────────────
Write-Step '1/5 检查 Python'
$launcher = $null
foreach ($candidate in @('python', 'py')) {
    $cmd = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($cmd) { $launcher = $cmd.Source; break }
}
if (-not $launcher) {
    throw 'PATH 中找不到 python。请先安装 Python 3.10+，安装时勾选 "Add python.exe to PATH"。'
}

$versionText = (& $launcher -c "import sys;print('%d.%d.%d' % sys.version_info[:3])").Trim()
$parts = $versionText.Split('.')
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 10)) {
    throw "需要 Python 3.10+，当前为 $versionText（$launcher）。"
}
Write-Ok "Python $versionText  ($launcher)"

# ── 2. 虚拟环境 ──────────────────────────────────────────────
Write-Step '2/5 准备虚拟环境 .venv'
$venvPython = Join-Path $WorkspaceRoot '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    Write-Ok '.venv 已存在，直接复用'
} else {
    & $launcher -m venv (Join-Path $WorkspaceRoot '.venv')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
        throw "虚拟环境创建失败（exit $LASTEXITCODE）。"
    }
    Write-Ok '已创建 .venv'
}

# ── 3. 安装 Swarms ───────────────────────────────────────────
Write-Step '3/5 安装 Swarms'
$spec = if ($NoFast) { 'swarms' } else { 'swarms[fast]' }
if ($SkipInstall) {
    Write-Note "已跳过安装（-SkipInstall / -CheckOnly），当前包规格：$spec"
} else {
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($uv) {
        Write-Note "使用 uv 安装 $spec ..."
        & $uv.Source pip install -U $spec --python $venvPython
    } else {
        Write-Note "使用 pip 安装 $spec ..."
        & $venvPython -m pip install -U $spec
    }
    if ($LASTEXITCODE -ne 0) { throw "依赖安装失败（exit $LASTEXITCODE）。" }
}

$swarmsVersion = (& $venvPython -c "import swarms;print(swarms.__version__)").Trim()
Write-Ok "swarms $swarmsVersion"
$hasFast = (& $venvPython -c "import importlib.util as u;print(all(u.find_spec(m) for m in ('routehub','rustworkx')))").Trim()
if ($hasFast -eq 'True') {
    Write-Ok 'rustworkx + routehub 已就绪，可用 backend="rustworkx"'
} else {
    Write-Alert '未安装 fast 额外依赖，GraphWorkflow 只能用 networkx 后端'
}

# ── 4. .env 与工作区目录 ─────────────────────────────────────
Write-Step '4/5 生成 doc\.env 与 agent_workspace/'
if (-not (Test-Path $DocDir)) {
    New-Item -ItemType Directory -Path $DocDir | Out-Null
}
$envPath = Join-Path $DocDir '.env'
if (-not (Test-Path $envPath)) {
    Set-FileUtf8NoBom -Path $envPath -Content $envTemplate
    Write-Ok '已创建 doc\.env'
} else {
    Write-Ok '.env 已存在，保留现有配置'
}

$keyVar = switch ($Provider) {
    'openai' { 'OPENAI_API_KEY' }
    'anthropic' { 'ANTHROPIC_API_KEY' }
    'groq' { 'GROQ_API_KEY' }
    'deepseek' { 'DEEPSEEK_API_KEY' }
}

$effectiveKey = $ApiKey
if (-not $effectiveKey) { $effectiveKey = [Environment]::GetEnvironmentVariable($keyVar) }
if (-not $effectiveKey) { $effectiveKey = [Environment]::GetEnvironmentVariable($keyVar, 'User') }

$envContent = [System.IO.File]::ReadAllText($envPath)

if ($effectiveKey) {
    $pattern = "(?m)^[ \t]*#?[ \t]*" + [regex]::Escape($keyVar) + '[ \t]*=[^\r\n]*'
    $line = "$keyVar=`"$effectiveKey`""
    if ($envContent -match $pattern) {
        $envContent = [regex]::Replace($envContent, $pattern, $line.Replace('$', '$$'))
    } else {
        $envContent = $envContent.TrimEnd() + "`r`n" + $line + "`r`n"
    }
    Set-FileUtf8NoBom -Path $envPath -Content $envContent
    $masked = $effectiveKey.Substring(0, [Math]::Min(6, $effectiveKey.Length)) + '...'
    Write-Ok "已写入 $keyVar = $masked"
    $envContent = [System.IO.File]::ReadAllText($envPath)
}

# 以 .env 实际内容为准判断是否至少配好一个 Key，而不是只看 -Provider
$configuredKeys = @()
foreach ($name in @('OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'GROQ_API_KEY', 'DEEPSEEK_API_KEY')) {
    if ($envContent -match ("(?m)^[ \t]*" + $name + '[ \t]*=[ \t]*"[^"\s][^"]*"')) {
        $configuredKeys += $name
    }
}
if ($configuredKeys.Count -gt 0) {
    Write-Ok ('已配置 Key：' + ($configuredKeys -join ', '))
} else {
    Write-Alert '尚未配置任何 API Key：可重跑 doc\setup.ps1 -ApiKey <你的Key> -Provider deepseek，或直接编辑 doc\.env'
}

# agent 运行目录跟随项目，与在 projects\swarmlab 下执行时的 cwd 一致
$workspaceDir = Join-Path $ProjectDir 'agent_workspace'
if (-not (Test-Path $workspaceDir)) {
    New-Item -ItemType Directory -Path $workspaceDir | Out-Null
    Write-Ok '已创建 agent_workspace/'
} else {
    Write-Ok 'agent_workspace/ 已存在'
}

# ── 5. 诊断 ─────────────────────────────────────────────────
Write-Step '5/5 环境诊断'
$swarmsExe = Join-Path $WorkspaceRoot '.venv\Scripts\swarms.exe'
if (Test-Path $swarmsExe) {
    $checkArgs = @('setup-check')
    if ($PSBoundParameters.ContainsKey('Verbose')) { $checkArgs += '--verbose' }
    & $swarmsExe @checkArgs
} else {
    Write-Alert '未找到 swarms.exe，跳过 setup-check'
}

Write-Note 'setup-check 的 torch / transformers 警告可忽略：调用云端 API 模型不需要本地推理依赖'
Write-Note 'setup-check 的 API Keys 行不包含 DEEPSEEK_API_KEY，DeepSeek 用户看到 ✗ 属误报，以 examples/01_single_agent.py 实跑为准'

Write-Note '离线自检：只构图、校验 DAG、打印执行分层，不消耗 token'
Push-Location $ProjectDir
try {
    & $venvPython examples/02_graph_fanout.py --dry-run
    if ($LASTEXITCODE -ne 0) { Write-Alert 'examples/02_graph_fanout.py --dry-run 未通过' }
    & $venvPython examples/03_rearrange.py --dry-run
    if ($LASTEXITCODE -ne 0) { Write-Alert 'examples/03_rearrange.py --dry-run 未通过' }
    & $venvPython -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --dry-run
    if ($LASTEXITCODE -ne 0) { Write-Alert 'E01 实验配置校验未通过' }

    if ($RunDemo) {
        Write-Step '在线演示（会真实调用模型并消耗 token）'
        & $venvPython examples/01_single_agent.py
        & $venvPython examples/02_graph_fanout.py
    }
} finally {
    Pop-Location
}

Write-Host "`n=== 完成 ===" -ForegroundColor Cyan
Write-Host "  激活环境 : .\.venv\Scripts\Activate.ps1"
Write-Host "  配置文件 : doc\.env"
Write-Host "  项目目录 : projects\swarmlab"
Write-Host "  单 Agent : python examples/01_single_agent.py"
Write-Host "  DAG 演示 : python examples/02_graph_fanout.py"
Write-Host "  拓扑简写 : python examples/03_rearrange.py"
Write-Host "  实验入口 : python -m swarmlab.runner --exp experiments/E01_single_vs_fanout/experiment.yaml --dry-run"
