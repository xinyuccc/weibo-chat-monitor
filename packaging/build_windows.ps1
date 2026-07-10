[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$BuildEnvironment,
    [switch]$SkipDependencyInstall,
    [switch]$SkipBrowserInstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not ("BuildPrivacyScanner" -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Text;

public static class BuildPrivacyScanner
{
    private static byte LowerAscii(byte value)
    {
        return value >= (byte)'A' && value <= (byte)'Z' ? (byte)(value + 32) : value;
    }

    public static bool ContainsUserPath(string path, string userProfile)
    {
        byte[] ascii = Encoding.ASCII.GetBytes(userProfile.ToLowerInvariant());
        byte[] utf16 = Encoding.Unicode.GetBytes(userProfile.ToLowerInvariant());
        int asciiMatched = 0;
        int utf16Matched = 0;
        using (FileStream stream = File.OpenRead(path))
        {
            int value;
            while ((value = stream.ReadByte()) >= 0)
            {
                byte current = LowerAscii((byte)value);
                asciiMatched = current == ascii[asciiMatched]
                    ? asciiMatched + 1
                    : (current == ascii[0] ? 1 : 0);
                if (asciiMatched == ascii.Length) return true;

                utf16Matched = current == utf16[utf16Matched]
                    ? utf16Matched + 1
                    : (current == utf16[0] ? 1 : 0);
                if (utf16Matched == utf16.Length) return true;
            }
        }
        return false;
    }
}
'@
}

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "This build script targets Windows only."
}

$ProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$SpecPath = Join-Path $PSScriptRoot "weibo_chat_monitor.spec"
$RequirementsPath = Join-Path $ProjectRoot "requirements-dev.txt"
$ConfigTemplatePath = Join-Path $ProjectRoot ".env.example"
$DistPath = Join-Path $ProjectRoot "dist"
$WorkPath = Join-Path $ProjectRoot "build\pyinstaller"

if (-not $BuildEnvironment) {
    $BuildEnvironment = Join-Path $ProjectRoot ".venv"
}
$BuildEnvironment = [System.IO.Path]::GetFullPath($BuildEnvironment)
$VenvPython = Join-Path $BuildEnvironment "Scripts\python.exe"

foreach ($requiredFile in @($SpecPath, $RequirementsPath, $ConfigTemplatePath, (Join-Path $ProjectRoot "main.py"))) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Required build input is missing: $requiredFile"
    }
}

$templateContent = Get-Content -LiteralPath $ConfigTemplatePath -Raw
$templateWithoutKnownPlaceholder = $templateContent.Replace("sk-your-api-key-here", "")
if ($templateWithoutKnownPlaceholder -match '(?i)\bsk-[a-z0-9_-]{12,}\b') {
    throw "The packaged configuration template appears to contain a real API key."
}
$secretAssignments = [regex]::Matches(
    $templateContent,
    '(?im)^\s*(DEEPSEEK_API_KEY|WEBHOOK_URL)\s*=\s*([^\r\n]*)$'
)
foreach ($assignment in $secretAssignments) {
    $key = $assignment.Groups[1].Value
    $value = $assignment.Groups[2].Value.Trim()
    if ($value -and -not ($key -eq "DEEPSEEK_API_KEY" -and $value -eq "sk-your-api-key-here")) {
        throw "The packaged configuration template contains a non-placeholder value for $key."
    }
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    $basePython = Get-Command -Name $Python -CommandType Application -ErrorAction Stop
    & $basePython.Source -m venv $BuildEnvironment
    if ($LASTEXITCODE -ne 0) { throw "Failed to create the isolated build environment." }
}

if (-not $SkipDependencyInstall) {
    & $VenvPython -m pip install -r $RequirementsPath
    if ($LASTEXITCODE -ne 0) { throw "Failed to install build dependencies." }
}

& $VenvPython -c "import PyInstaller, playwright"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller and Playwright must be installed in the build environment."
}

$previousBrowserPath = $env:PLAYWRIGHT_BROWSERS_PATH
$previousBrowserGc = $env:PLAYWRIGHT_SKIP_BROWSER_GC
$env:PLAYWRIGHT_BROWSERS_PATH = "0"
$env:PLAYWRIGHT_SKIP_BROWSER_GC = "1"

try {
    if (-not $SkipBrowserInstall) {
        $LocalBrowserPath = [System.IO.Path]::GetFullPath((Join-Path $BuildEnvironment "Lib\site-packages\playwright\driver\package\.local-browsers"))
        $ExpectedPrefix = $BuildEnvironment.TrimEnd('\') + '\'
        if (-not $LocalBrowserPath.StartsWith($ExpectedPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to clean a browser path outside the isolated build environment."
        }
        if (Test-Path -LiteralPath $LocalBrowserPath -PathType Container) {
            Remove-Item -LiteralPath $LocalBrowserPath -Recurse -Force
        }
        & $VenvPython -m playwright install chromium --no-shell
        if ($LASTEXITCODE -ne 0) { throw "Failed to install the matching Playwright Chromium build." }
    }

    & $VenvPython -m PyInstaller `
        --noconfirm `
        --clean `
        --distpath $DistPath `
        --workpath $WorkPath `
        $SpecPath
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
}
finally {
    $env:PLAYWRIGHT_BROWSERS_PATH = $previousBrowserPath
    $env:PLAYWRIGHT_SKIP_BROWSER_GC = $previousBrowserGc
}

$BuiltExecutable = Join-Path $DistPath "WeiboChatMonitor\WeiboChatMonitor.exe"
if (-not (Test-Path -LiteralPath $BuiltExecutable -PathType Leaf)) {
    throw "Build completed without the expected executable."
}

$BuiltDirectory = Split-Path -Parent $BuiltExecutable
$BrowserLinksPath = [System.IO.Path]::GetFullPath((Join-Path $BuiltDirectory "_internal\playwright\driver\package\.local-browsers\.links"))
$BuiltPrefix = [System.IO.Path]::GetFullPath($BuiltDirectory).TrimEnd('\') + '\'
if (-not $BrowserLinksPath.StartsWith($BuiltPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to clean Playwright metadata outside the build output."
}
if (Test-Path -LiteralPath $BrowserLinksPath -PathType Container) {
    Remove-Item -LiteralPath $BrowserLinksPath -Recurse -Force
}

$sensitiveFiles = Get-ChildItem -LiteralPath $BuiltDirectory -Recurse -File | Where-Object {
    $_.Name -in @(".env", "config.env", "weibo_cookies.json", "weibo_cookies.bin") -or
    $_.Name -like "qrcode_*.png" -or
    $_.Name -like "login_page_*.png" -or
    $_.Name -match "\.(db|db-wal|db-shm|log)$"
}
if ($sensitiveFiles) {
    $unexpectedNames = ($sensitiveFiles | Select-Object -ExpandProperty Name -Unique) -join ", "
    throw "Sensitive runtime files were found in the build output: $unexpectedNames"
}

$userProfile = [System.IO.Path]::GetFullPath([System.Environment]::GetFolderPath("UserProfile")).TrimEnd('\')
$pathLeaks = Get-ChildItem -LiteralPath $BuiltDirectory -Recurse -File | Where-Object {
    [BuildPrivacyScanner]::ContainsUserPath($_.FullName, $userProfile)
}
if ($pathLeaks) {
    $leakNames = ($pathLeaks | Select-Object -ExpandProperty FullName) -join ", "
    throw "Build output contains the build user's absolute profile path: $leakNames"
}

$ReadmePath = Join-Path $ProjectRoot "README.md"
Copy-Item -LiteralPath $ReadmePath -Destination (Join-Path $BuiltDirectory "README.md") -Force

Write-Output "Build complete: $BuiltExecutable"
Write-Output "Runtime configuration is external: %LOCALAPPDATA%\WeiboChatMonitor\config.env"
Write-Output "The build does not intentionally include .env, cookies, databases, logs, backups, summaries, or drafts."
