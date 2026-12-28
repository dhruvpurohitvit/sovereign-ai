# Sovereign AI for Windows 10 and 11:
#   irm https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.ps1 | iex
# Everything goes into C:\Users\<you>\Sovereign. Run it again to update; your chats and files stay.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$source = if ($env:SOVEREIGN_SOURCE) { $env:SOVEREIGN_SOURCE } else { 'https://github.com/dhruvpurohitvit/sovereign-ai/archive/refs/heads/main.zip' }
$app = if ($env:SOVEREIGN_HOME) { $env:SOVEREIGN_HOME } else { Join-Path $HOME 'Sovereign' }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('sovereign-' + [guid]::NewGuid())
New-Item -ItemType Directory -Force $app, $tmp | Out-Null
function Has($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Get-File($url, $to) {
  for ($i = 1; ; $i++) { try { Invoke-WebRequest $url -OutFile $to -UseBasicParsing; return } catch { if ($i -ge 4) { throw }; Start-Sleep (5 * $i) } }
}
try {
  if (-not (Has uv)) {
    Write-Host 'Getting uv, which looks after Python'
    Get-File 'https://astral.sh/uv/install.ps1' "$tmp\uv.ps1"
    powershell -NoProfile -ExecutionPolicy Bypass -File "$tmp\uv.ps1" | Out-Null
    $env:Path = "$HOME\.local\bin;$env:Path"
    if (-not (Has uv)) { throw 'uv was not installed. Install it from https://docs.astral.sh/uv and run this again.' }
  }
  $node = Join-Path $app '.node'
  if (-not (Has npm) -and -not (Test-Path "$node\npm.cmd")) {
    Write-Host 'Getting Node.js, which builds the web app once (about 35 MB)'
    $dist = 'https://nodejs.org/dist/latest-v22.x'
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'x64' }
    Get-File "$dist/SHASUMS256.txt" "$tmp\sums.txt"
    $line = Select-String -Path "$tmp\sums.txt" -Pattern "^(\w+)\s+(node-v[\d.]+-win-$arch\.zip)$" | Select-Object -First 1
    $sha, $name = $line.Matches[0].Groups[1].Value, $line.Matches[0].Groups[2].Value
    Get-File "$dist/$name" "$tmp\node.zip"
    if ((Get-FileHash "$tmp\node.zip" -Algorithm SHA256).Hash -ne $sha) { throw 'The Node.js download was damaged. Run this again.' }
    Expand-Archive "$tmp\node.zip" "$tmp\node"
    Move-Item (Get-ChildItem "$tmp\node" -Directory | Select-Object -First 1).FullName $node
  }
  if (Test-Path "$node\npm.cmd") { $env:Path = "$node;$env:Path" }

  if ((Test-Path "$app\.venv\Scripts\python.exe") -and (Test-Path "$app\.sovereign\sovereign.pid")) {
    & "$app\.venv\Scripts\python.exe" "$app\sovereign.py" stop
  }
  Write-Host "Getting Sovereign AI into $app"
  if (Test-Path $source) { Copy-Item $source "$tmp\app.zip" } else { Get-File $source "$tmp\app.zip" }
  Expand-Archive "$tmp\app.zip" "$tmp\app"
  $new = (Get-ChildItem "$tmp\app" -Recurse -Depth 2 -Filter sovereign.py | Select-Object -First 1).DirectoryName
  Copy-Item "$new\*" $app -Recurse -Force
} finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force "$app\bin" | Out-Null
Set-Content -Encoding ascii "$app\bin\sovereign.cmd" '@"%~dp0..\.venv\Scripts\python.exe" "%~dp0..\sovereign.py" %*'
$user = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($user -split ';') -notcontains "$app\bin") { [Environment]::SetEnvironmentVariable('Path', "$user;$app\bin".TrimStart(';'), 'User') }
$env:Path += ";$app\bin"

uv python install -q 3.12
if ($LASTEXITCODE) { throw 'Python could not be downloaded. Check your internet connection and run this again.' }
$python = uv python find --managed-python 3.12
$env:PYTHONUTF8 = '1'
$options = if ($env:SOVEREIGN_ARGS) { $env:SOVEREIGN_ARGS -split ' ' } else { @() }
& $python "$app\sovereign.py" @options
if ($LASTEXITCODE) { throw 'Setup stopped. The reason is shown above. Fix it and run this again; it carries on from there.' }
Write-Host "`nNext time, open a new terminal and type:  sovereign"
