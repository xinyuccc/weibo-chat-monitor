[CmdletBinding()]
param(
    [ValidateSet("status", "doctor", "query", "summary", "comeback", "backup", "login", "run")]
    [string]$Action = "status",

    [string]$Executable,
    [string]$Python = "python",

    [string]$Sender,
    [string]$FromTime,
    [string]$ToTime,
    [ValidateRange(1, 500)]
    [int]$Limit = 50,

    [ValidateSet("today", "yesterday", "3h")]
    [string]$Range = "today",
    [switch]$SaveFile,

    [ValidateRange(1, [int]::MaxValue)]
    [int]$MessageId,
    [ValidateSet("sharp", "sarcastic", "humorous", "rational")]
    [string]$Style = "rational",

    [switch]$Send,
    [switch]$EnableSummary,
    [switch]$Notify,
    [switch]$AutoReply,
    [switch]$AutoSend,

    [ValidateSet("PROCESS")]
    [string]$ConfirmExternalProcessing,
    [ValidateSet("WRITE")]
    [string]$ConfirmWrite,
    [ValidateSet("SEND")]
    [string]$ConfirmSend,
    [ValidateSet("NOTIFY")]
    [string]$ConfirmNotify,
    [ValidateSet("AUTO_REPLY")]
    [string]$ConfirmAutoReply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\..\.."))
$MainScript = Join-Path $ProjectRoot "main.py"
$DefaultExecutable = Join-Path $ProjectRoot "dist\WeiboChatMonitor\WeiboChatMonitor.exe"

function Assert-Confirmation {
    param(
        [AllowNull()][string]$Actual,
        [Parameter(Mandatory = $true)][string]$Expected,
        [Parameter(Mandatory = $true)][string]$Reason
    )

    if ($Actual -cne $Expected) {
        throw "$Reason Re-run only after explicit user confirmation and pass the required confirmation token."
    }
}

function Resolve-Runtime {
    $requestedExecutable = if (-not [string]::IsNullOrWhiteSpace($Executable)) {
        $Executable
    } elseif (-not [string]::IsNullOrWhiteSpace($env:WEIBO_MONITOR_EXE)) {
        $env:WEIBO_MONITOR_EXE
    } else {
        $null
    }

    if ($requestedExecutable) {
        if (-not (Test-Path -LiteralPath $requestedExecutable -PathType Leaf)) {
            throw "Configured executable was not found. Pass -Executable <path-to-WeiboChatMonitor.exe> or set WEIBO_MONITOR_EXE."
        }
        $resolvedExecutable = (Resolve-Path -LiteralPath $requestedExecutable -ErrorAction Stop).Path
        if ([System.IO.Path]::GetExtension($resolvedExecutable) -ine ".exe") {
            throw "-Executable must point to a Windows .exe file."
        }
        return [pscustomobject]@{
            Program = $resolvedExecutable
            PrefixArguments = @()
            Kind = "packaged executable"
        }
    }

    if (Test-Path -LiteralPath $DefaultExecutable -PathType Leaf) {
        return [pscustomobject]@{
            Program = $DefaultExecutable
            PrefixArguments = @()
            Kind = "packaged executable"
        }
    }

    if (-not (Test-Path -LiteralPath $MainScript -PathType Leaf)) {
        throw "No WeiboChatMonitor runtime found. Pass -Executable <path-to-WeiboChatMonitor.exe> or set WEIBO_MONITOR_EXE. The repository source fallback is unavailable in a standalone Skill installation."
    }

    $pythonCommand = Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue
    if (-not $pythonCommand) {
        throw "The repository source entry point exists, but Python was not found. Pass -Executable <path-to-WeiboChatMonitor.exe> or set WEIBO_MONITOR_EXE."
    }
    return [pscustomobject]@{
        Program = $pythonCommand.Source
        PrefixArguments = @($MainScript)
        Kind = "Python source"
    }
}

$runtime = Resolve-Runtime

if ($Action -ne "run" -and $EnableSummary) {
    throw "-EnableSummary is valid only with -Action run."
}
if ($Action -notin @("run", "summary") -and ($Notify -or $ConfirmNotify)) {
    throw "Webhook notification options are valid only with -Action run or -Action summary."
}
if ($Action -ne "summary" -and $SaveFile) {
    throw "-SaveFile is valid only with -Action summary."
}

if ($Action -eq "status") {
    $appHome = if ($env:WEIBO_MONITOR_HOME) {
        $env:WEIBO_MONITOR_HOME
    } elseif ($env:LOCALAPPDATA) {
        Join-Path $env:LOCALAPPDATA "WeiboChatMonitor"
    } else {
        Join-Path $HOME "AppData\Local\WeiboChatMonitor"
    }
    $configPath = if ($env:WEIBO_MONITOR_CONFIG) {
        $env:WEIBO_MONITOR_CONFIG
    } elseif ($runtime.Kind -eq "Python source" -and (Test-Path -LiteralPath (Join-Path $ProjectRoot ".env") -PathType Leaf)) {
        Join-Path $ProjectRoot ".env"
    } else {
        Join-Path $appHome "config.env"
    }
    $configurationState = if (Test-Path -LiteralPath $configPath -PathType Leaf) { "present" } else { "missing" }
    $processState = if (Get-Process -Name "WeiboChatMonitor" -ErrorAction SilentlyContinue) { "running" } else { "not running" }

    Write-Output "Runtime: $($runtime.Kind)"
    Write-Output "External configuration: $configurationState"
    Write-Output "Packaged monitor process: $processState"
    exit 0
}

$arguments = @()

switch ($Action) {
    "doctor" {
        $arguments += "doctor"
    }
    "query" {
        $arguments += "query"
        if ($Sender) { $arguments += @("--sender", $Sender) }
        if ($FromTime) { $arguments += @("--from", $FromTime) }
        if ($ToTime) { $arguments += @("--to", $ToTime) }
        $arguments += @("--limit", $Limit.ToString([System.Globalization.CultureInfo]::InvariantCulture))
    }
    "summary" {
        Assert-Confirmation $ConfirmExternalProcessing "PROCESS" "Summary generation sends private chat content to the configured AI provider."
        Assert-Confirmation $ConfirmWrite "WRITE" "Summary generation stores data in the local database and may write a Markdown file."
        $arguments += @("summary", "--range", $Range)
        if ($SaveFile) {
            $arguments += "--save-file"
        }
        if ($Notify) {
            Assert-Confirmation $ConfirmNotify "NOTIFY" "Webhook notification sends the generated summary to a separately configured external service."
            $arguments += "--notify"
        } elseif ($ConfirmNotify) {
            throw "-ConfirmNotify is invalid without -Notify."
        }
    }
    "comeback" {
        if ($MessageId -lt 1) { throw "-MessageId is required for comeback generation." }
        Assert-Confirmation $ConfirmExternalProcessing "PROCESS" "Reply generation sends private chat context to the configured AI provider."
        $arguments += @("comeback", "--msg-id", $MessageId.ToString([System.Globalization.CultureInfo]::InvariantCulture), "--style", $Style)
        if ($Send) {
            Assert-Confirmation $ConfirmSend "SEND" "Sending publishes a generated reply to the configured Weibo group."
            $arguments += "--send"
        } elseif ($ConfirmSend) {
            throw "-ConfirmSend is invalid without -Send."
        }
    }
    "backup" {
        Assert-Confirmation $ConfirmWrite "WRITE" "Backup creates a new local database file."
        $arguments += "backup"
    }
    "login" {
        Assert-Confirmation $ConfirmWrite "WRITE" "Login stores a local Weibo session cookie."
        $arguments += "login"
    }
    "run" {
        Assert-Confirmation $ConfirmWrite "WRITE" "Monitoring writes captured messages and logs locally."
        if ($Notify -and -not $EnableSummary) {
            throw "-Notify requires -EnableSummary."
        }
        if ($ConfirmNotify -and -not $Notify) {
            throw "-ConfirmNotify is invalid without -Notify."
        }
        if ($AutoSend -and -not $AutoReply) {
            throw "-AutoSend requires -AutoReply."
        }
        if (($ConfirmSend -or $ConfirmAutoReply) -and -not $AutoSend) {
            throw "Send confirmation tokens are invalid without -AutoSend."
        }

        $usesExternalProcessing = $EnableSummary -or $AutoReply
        if ($usesExternalProcessing) {
            Assert-Confirmation $ConfirmExternalProcessing "PROCESS" "AI features send private chat content to the configured AI provider."
        } elseif ($ConfirmExternalProcessing) {
            throw "-ConfirmExternalProcessing is invalid unless -EnableSummary or -AutoReply is selected."
        }

        $arguments += "run"
        if ($EnableSummary) {
            $arguments += "--summary"
        } else {
            # Keep the privacy default even when the wrapper targets an older executable.
            $arguments += "--no-summary"
        }
        if ($Notify) {
            Assert-Confirmation $ConfirmNotify "NOTIFY" "Webhook notification sends generated summaries to a separately configured external service."
            $arguments += "--notify"
        }
        if ($AutoReply) {
            $arguments += "--auto-reply"
            if ($AutoSend) {
                Assert-Confirmation $ConfirmSend "SEND" "Automatic replies publish outbound messages to Weibo."
                Assert-Confirmation $ConfirmAutoReply "AUTO_REPLY" "Automatic send mode publishes without per-message review."
                $arguments += "--auto-send"
            }
        }
    }
}

$program = $runtime.Program
$prefixArguments = @($runtime.PrefixArguments)
& $program @prefixArguments @arguments
exit $LASTEXITCODE
