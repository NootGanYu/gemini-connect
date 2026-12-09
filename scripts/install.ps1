[CmdletBinding()]
param([string[]]$ChromeId = @(), [switch]$Web, [switch]$Desktop, [switch]$Shortcut, [string]$PythonExe = '')
$ErrorActionPreference = 'Stop'
function Run([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}
function Select-PythonCommand([string]$Preferred) {
    if ($Preferred) { return @{ Exe = $Preferred; Args = @() } }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        # 校验 py --list-paths 中解释器路径真实存在，跳过已卸载残留条目
        $lines = & py --list-paths 2>$null
        foreach ($line in $lines) {
            if ($line -match '^\s*-V:([^\s]+)\s+\*?\s*(.+?\.exe)\s*$') {
                $exe = $Matches[2].Trim()
                if (Test-Path $exe) {
                    return @{ Exe = $exe; Args = @() }
                }
            }
        }
        return @{ Exe = 'py'; Args = @('-3') }
    }
    return @{ Exe = 'python'; Args = @() }
}
$repo = Split-Path $PSScriptRoot
$install = if ($env:GEMINI_CONNECT_INSTALL_DIR) { $env:GEMINI_CONNECT_INSTALL_DIR } else { Join-Path $env:LOCALAPPDATA 'GeminiConnect\install' }
$venv = Join-Path $install 'venv'
$bin = Join-Path $venv 'Scripts'
$python = Join-Path $bin 'python.exe'
if (!(Test-Path $python)) {
    $pySpec = Select-PythonCommand $PythonExe
    Run $pySpec.Exe ($pySpec.Args + @('-m', 'venv', $venv))
}
$backendSpec = if ($Desktop) { (Join-Path $repo 'backend') + '[desktop]' } else { Join-Path $repo 'backend' }
$packages = @($backendSpec)
if ($Web) { $packages += Join-Path $repo 'plugins\web' }
Run $python (@('-m','pip','install') + $packages)
if ($Desktop) {
    # 将独立桌面伴侣所需的只读前端静态资源与内置 Skill 同步进安装后的包目录
    $pkgRoot = (& $python -c "import gemini_connect, pathlib; print(pathlib.Path(gemini_connect.__file__).parent)").Trim()
    $uiDest = Join-Path $pkgRoot 'ui_assets'
    New-Item -ItemType Directory -Force (Join-Path $uiDest 'icons') | Out-Null
    foreach ($rel in @('api.js','client.js','index.html','panel.js','renderers.js','style.css','icons\icon.svg','icons\icon.ico','icons\icon-16.png','icons\icon-32.png','icons\icon-48.png','icons\icon-128.png','icons\icon-256.png')) {
        $src = Join-Path (Join-Path $repo 'extension\src') $rel
        if (Test-Path $src) {
            Copy-Item $src (Join-Path $uiDest $rel) -Force
        }
    }
    $skillSrc = Join-Path $repo 'skills\gemini-connect-local-code'
    if (Test-Path $skillSrc) {
        $skillDest = Join-Path $pkgRoot 'skills\gemini-connect-local-code'
        New-Item -ItemType Directory -Force $skillDest | Out-Null
        Copy-Item (Join-Path $skillSrc '*') $skillDest -Recurse -Force
    }
}
if ($Web -and !$env:GEMINI_CONNECT_WEB_BROWSER_BIN) { Run $python @('-m','playwright','install','chromium','--only-shell') }
$bridge = Join-Path $bin 'gemini-connect.exe'
Run $bridge @('init')
$arguments = @('install-host')
foreach ($id in ($ChromeId -split ',' | Where-Object { $_ })) { $arguments += @('--chrome-id', $id) }
Run $bridge $arguments
$cliDir = Join-Path $install 'bin'
New-Item -ItemType Directory -Force $cliDir | Out-Null
Copy-Item $bridge (Join-Path $cliDir 'gemini-connect.exe') -Force
$userPath = [Environment]::GetEnvironmentVariable('Path','User')
if ($cliDir -notin ($userPath -split ';')) {
    [Environment]::SetEnvironmentVariable('Path', (($userPath, $cliDir | Where-Object { $_ }) -join ';'), 'User')
}
if ($Desktop -and $Shortcut) {
    $desktopPath = [Environment]::GetFolderPath('Desktop')
    $lnkPath = Join-Path $desktopPath 'Gemini Connect.lnk'
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = Join-Path $bin 'pythonw.exe'
    $sc.Arguments = '-m gemini_connect.cli app'
    $sc.WorkingDirectory = $env:USERPROFILE
    $icoPath = Join-Path $uiDest 'icons\icon.ico'
    if (Test-Path $icoPath) {
        $sc.IconLocation = "$icoPath,0"
    }
    $sc.Description = 'Gemini Connect 独立桌面审批伴侣（配合官方 Gemini 桌面客户端）'
    $sc.Save()
    Write-Output "Created desktop shortcut: $lnkPath"
}
Write-Output "Installed $bridge. Open a new terminal to use gemini-connect."
if ($Desktop) {
    Write-Output 'Run "gemini-connect app" to launch MCP service + HTTPS tunnel + desktop approval companion together.'
}
if (!(Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Output 'For a free HTTPS tunnel, install cloudflared with winget install Cloudflare.cloudflared.'
}
