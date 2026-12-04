#requires -Version 7.0
<#
Run the fixed Terminal-Bench 2.1 subset through Harbor, with OpenCode as the harness and M365 Copilot as the model,
through bridge/bridge.py and the API in api/.

Why: the same 20 tasks, Harbor version and OpenCode version as ../cloud-and-local-coding-harness (bench-harbor.ps1
there), so the numbers can be held against that repo's seats. One seat only: the model behind the bridge.

Before starting, by hand:
  api:    $env:COPILOT_HISTORY='full'; npm run serve          (port 8791, signed-in profile)
  bridge: $env:BRIDGE_TOKEN='...'; uv run bridge.py           (port 8792)
  Docker Desktop running; `uv tool install harbor==0.27.0`; dataset from `harbor datasets download`.

    $env:BRIDGE_TOKEN = Get-Content <token file>
    .\bench\harbor\run-subset.ps1                          # all 20 tasks
    .\bench\harbor\run-subset.ps1 -Only fix-git -Round smoke

Out:
  $JobsDir/<round>-<seat>/   Harbor's job directory. Its config.json and the trial logs hold the bridge token,
                             so it lives outside the repo.
  $JobsDir/bench.log         timestamped run log, meters and chat counts before and after.
  bench/harbor/results/harbor-<round>-<seat>.jsonl   one row per trial, from harbor-summary.py, no token.

After: the run leaves dozens of chats per task. Stop the API, then `node src/cleanup-tests.js --api-chats` in api/.
#>
[CmdletBinding()]
param(
    [string] $Round = 'r1',
    [string[]] $Only = @(),
    [int] $Attempts = 1,
    # The model id the API takes: a tone from the live menu. GPT-6.2 is metered (~40 chats a day) and a run here
    # needs several hundred chats, so the default is the unmetered GPT-6.
    [string] $Tone = 'Gpt_6_Sol_Chat',
    [string] $Seat = 'm365-gpt6',
    # The bridge estimates tokens as characters / 4. 34000 - 4000 output = 30000 tokens = ~120k characters, under
    # the 128k composer cap, so OpenCode compacts before a prompt stops fitting.
    [int] $Context = 34000,
    # About 5 of 6 agent turns needed one repair turn in the smoke runs, so a turn takes two Copilot chats.
    [double] $AgentTimeoutMultiplier = 4.0,
    # The API runs one conversation at a time; a second trial would only queue behind the first and spend its
    # own timeout waiting.
    [int] $Concurrent = 1,
    [string] $BridgeUrl = 'http://127.0.0.1:8792',
    [string] $ApiUrl = 'http://127.0.0.1:8791',
    [string] $JobsDir = (Join-Path $env:LOCALAPPDATA 'm365-harbor-jobs'),
    [string] $TaskDir = (Join-Path $env:USERPROFILE 'harbor-data\terminal-bench-2-1'),
    [string] $SubsetFile = (Join-Path $PSScriptRoot 'harbor-subset.txt'),
    [string] $OpenCodeVersion = '1.18.30'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'

$Only = @($Only | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
New-Item -ItemType Directory -Path $JobsDir -Force | Out-Null
$results_dir = Join-Path $PSScriptRoot 'results'
New-Item -ItemType Directory -Path $results_dir -Force | Out-Null
$bench_log = Join-Path $JobsDir 'bench.log'
$ledger = Join-Path $PSScriptRoot '..' '..' 'api' '.api-chats.jsonl'

function Write-Bench {
    # One timestamped line to the console and to bench.log. Why a file: the run takes hours and is read in the
    # morning. In: the text. Out: nothing.
    param([string]$Text)
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $Text"
    Write-Host $line
    Add-Content -Path $bench_log -Value $line -Encoding utf8
}

$tasks = @(Get-Content $SubsetFile | Where-Object { $_ -and -not $_.StartsWith('#') })
if ($Only.Count -gt 0) { $tasks = @($tasks | Where-Object { $Only -contains $_ }) }
if ($tasks.Count -eq 0) { Write-Host "ERROR: no tasks selected from $SubsetFile with -Only $($Only -join ',')" -ForegroundColor Red; exit 2 }

# Everything the run needs is checked before Harbor starts: a missing piece otherwise shows up an hour in, as a
# trial that failed for a reason that has nothing to do with the model.
if (-not $env:BRIDGE_TOKEN) { Write-Host 'ERROR: set BRIDGE_TOKEN to the token the bridge was started with' -ForegroundColor Red; exit 2 }
if (-not (Get-Command harbor -ErrorAction SilentlyContinue)) { Write-Host 'ERROR: harbor not on PATH; uv tool install harbor==0.27.0' -ForegroundColor Red; exit 2 }
if (-not (Test-Path $TaskDir)) { Write-Host "ERROR: no dataset at $TaskDir; harbor datasets download terminal-bench/terminal-bench-2-1" -ForegroundColor Red; exit 2 }

Write-Bench "checking Docker, expecting a server version"
docker info --format '{{.ServerVersion}}' 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Bench 'ERROR: docker info failed; start Docker Desktop'; exit 2 }

Write-Bench "checking the API at $ApiUrl/health, expecting status ready, history full, $Tone in the menu"
try { $health = Invoke-RestMethod "$ApiUrl/health" -TimeoutSec 10 }
catch { Write-Bench "ERROR: API not answering at $ApiUrl ($($_.Exception.Message)); start it with COPILOT_HISTORY=full"; exit 2 }
if ($health.status -ne 'ready') { Write-Bench "ERROR: API status is '$($health.status)', expected ready"; exit 2 }
if ($health.history -ne 'full') { Write-Bench "ERROR: API history is '$($health.history)', expected full (COPILOT_HISTORY=full)"; exit 2 }
if ($health.availableTones -notcontains $Tone) { Write-Bench "ERROR: $Tone is not in the live menu: $($health.availableTones -join ', ')"; exit 2 }

Write-Bench "checking the bridge at $BridgeUrl/v1/models with the token, expecting 200"
try { Invoke-RestMethod "$BridgeUrl/v1/models" -Headers @{ Authorization = "Bearer $env:BRIDGE_TOKEN" } -TimeoutSec 10 | Out-Null }
catch { Write-Bench "ERROR: bridge check failed ($($_.Exception.Message)); is it running, with this BRIDGE_TOKEN?"; exit 2 }

# Chats are the real cost here: every agent turn is one new Copilot chat, two when it needed a repair.
$chats_before = if (Test-Path $ledger) { @(Get-Content $ledger | Where-Object { $_.Trim() }).Count } else { 0 }
# /health has no metering until the API's first turn after a start; say so instead of failing.
$meters_before = if ($health.PSObject.Properties['metering'] -and $health.metering) { $health.metering.meters | ConvertTo-Json -Compress -Depth 4 } else { 'not read yet (no turn since the API started)' }

$job_name = "$Round-$Seat"
# The container reaches services on this machine as host.docker.internal; Docker Desktop delivers them from
# 127.0.0.1, which the bridge's loopback check accepts.
$container_base = $BridgeUrl -replace '127\.0\.0\.1|localhost', 'host.docker.internal'
$overlay = @{ provider = @{ m365 = @{
            npm     = '@ai-sdk/openai-compatible'
            options = @{ baseURL = "$container_base/v1"; apiKey = $env:BRIDGE_TOKEN; chunkTimeout = 1800000; headerTimeout = 1800000 }
            models  = @{ $Tone = @{ limit = @{ context = $Context; output = 4000 } } } } } }
$job = [ordered]@{
    job_name                       = $job_name
    jobs_dir                       = ($JobsDir -replace '\\', '/')
    n_attempts                     = $Attempts
    n_concurrent_trials            = $Concurrent
    agent_setup_timeout_multiplier = 5.0
    agents                         = @(@{ name = 'opencode'; model_name = "m365/$Tone"; kwargs = @{ version = $OpenCodeVersion; opencode_config = $overlay } })
    datasets                       = @(@{ path = ($TaskDir -replace '\\', '/'); task_names = $tasks })
}
$job_file = Join-Path $JobsDir "$job_name.job.json"
$job | ConvertTo-Json -Depth 12 | Set-Content -Path $job_file -Encoding utf8

$harbor_log = Join-Path $JobsDir "$job_name.harbor.log"
Write-Bench "=== round $Round, seat $Seat (m365/$Tone), $($tasks.Count) tasks, $Attempts attempt(s), agent timeout x$AgentTimeoutMultiplier ==="
Write-Bench "starting harbor, job $job_file, output to $harbor_log; ledger has $chats_before chats"
Write-Bench "meters before: $meters_before"
harbor run -c $job_file -y --n-concurrent-agents 1 --agent-timeout-multiplier $AgentTimeoutMultiplier *>&1 |
    Tee-Object -FilePath $harbor_log | Out-Null
$harbor_exit = $LASTEXITCODE
Get-Content $harbor_log -Tail 14 | ForEach-Object { Write-Bench "  $_" }
Write-Bench "harbor exited $harbor_exit"

$summary = Join-Path $results_dir "harbor-$job_name.jsonl"
$line = python (Join-Path $PSScriptRoot 'harbor-summary.py') --job (Join-Path $JobsDir $job_name) --seat $Seat --out $summary 2>&1
$line | ForEach-Object { Write-Bench "  $_" }

$chats_after = if (Test-Path $ledger) { @(Get-Content $ledger | Where-Object { $_.Trim() }).Count } else { 0 }
Write-Bench "chats used: $($chats_after - $chats_before) (ledger $chats_before -> $chats_after)"
try {
    $health_after = Invoke-RestMethod "$ApiUrl/health" -TimeoutSec 10
    $meters_after = if ($health_after.PSObject.Properties['metering'] -and $health_after.metering) { $health_after.metering.meters | ConvertTo-Json -Compress -Depth 4 } else { 'not read (no turn reported metering)' }
    Write-Bench "meters after: $meters_after"
}
catch { Write-Bench "meters after: API not answering ($($_.Exception.Message))" }
Write-Bench "=== round $Round done. Cleanup: stop the API, then in api/: node src/cleanup-tests.js --api-chats ==="
