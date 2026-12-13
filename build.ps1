# Builds Clawd.exe (one file, no Python needed to run it) and a zip of the Python version.
# Usage, from this folder:  powershell -ExecutionPolicy Bypass -File build.ps1
# Needs Python 3 on the build machine. Everything it installs goes into .build-venv, and the results go into dist\.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$version = (python clawd.pyw --version).Trim() -replace '^Clawd ', ''
Write-Host "Building Clawd $version"

if (-not (Test-Path .build-venv\Scripts\python.exe)) {
    python -m venv .build-venv
}
$py = Resolve-Path .build-venv\Scripts\python.exe
& $py -m pip install --quiet --disable-pip-version-check --upgrade "pyinstaller>=6.16"
if ($LASTEXITCODE) { throw 'Could not install PyInstaller' }

New-Item -ItemType Directory -Force build, dist | Out-Null
python clawd.pyw --icon build\clawd.ico
if ($LASTEXITCODE) { throw 'Could not make the icon' }

# file details shown in Explorer > Properties > Details
$v = ($version.Split('.') + @('0', '0', '0'))[0..3] -join ', '
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($v), prodvers=($v), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'Clawd desktop buddy'),
      StringStruct('FileVersion', '$version'),
      StringStruct('InternalName', 'Clawd'),
      StringStruct('OriginalFilename', 'Clawd.exe'),
      StringStruct('ProductName', 'Clawd'),
      StringStruct('ProductVersion', '$version'),
      StringStruct('LegalCopyright', 'MIT License. Fan-made, not affiliated with Anthropic.')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Encoding utf8 build\version.txt

$build = (Resolve-Path build).Path  # PyInstaller reads these relative to --specpath, so pass full paths
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name Clawd `
    --icon "$build\clawd.ico" --version-file "$build\version.txt" `
    --distpath "$PSScriptRoot\dist" --workpath "$build\pyinstaller" --specpath $build `
    "$PSScriptRoot\clawd.pyw"
if ($LASTEXITCODE) { throw 'PyInstaller failed' }

# the Python version, for people who'd rather run the script
$zip = "dist\Clawd-$version-python.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path clawd.pyw, README.md, LICENSE -DestinationPath $zip

Get-ChildItem dist | ForEach-Object {
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    '{0,-28} {1,8:N0} KB  sha256 {2}' -f $_.Name, ($_.Length / 1KB), $hash
}
