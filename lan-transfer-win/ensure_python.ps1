param(
    [Parameter(Mandatory = $true)]
    [string]$OutFile
)

$ErrorActionPreference = "Continue"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {
}

function Test-UsablePython {
    param([string]$Exe)
    if ([string]::IsNullOrWhiteSpace($Exe)) { return $false }
    if ($Exe -like "*\WindowsApps\*") { return $false }
    if (-not (Test-Path -LiteralPath $Exe)) { return $false }
    & $Exe -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 1>$null 2>$null
    return $LASTEXITCODE -eq 0
}

function Add-Candidate {
    param($List, [string]$Exe)
    if ([string]::IsNullOrWhiteSpace($Exe)) { return }
    $Exe = $Exe.Trim()
    if ($List -notcontains $Exe) {
        [void]$List.Add($Exe)
    }
}

$candidates = New-Object System.Collections.Generic.List[string]

$pyCmd = Get-Command py -ErrorAction SilentlyContinue
if ($pyCmd -and $pyCmd.Source -notlike "*\WindowsApps\*") {
    $listed = & $pyCmd.Source -3 -c "import sys; print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $listed) {
        Add-Candidate $candidates (($listed | Select-Object -Last 1).ToString())
    }
}

Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object {
    Add-Candidate $candidates $_.Source
}

$scanRoots = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python"),
    (Join-Path $env:ProgramFiles "Python")
)
if (${env:ProgramFiles(x86)}) {
    $scanRoots += (Join-Path ${env:ProgramFiles(x86)} "Python")
}
foreach ($root in $scanRoots) {
    if (-not (Test-Path -LiteralPath $root)) { continue }
    Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        Add-Candidate $candidates (Join-Path $_.FullName "python.exe")
    }
}
Get-ChildItem -Path "C:\Python*" -Directory -ErrorAction SilentlyContinue | ForEach-Object {
    Add-Candidate $candidates (Join-Path $_.FullName "python.exe")
}

foreach ($exe in $candidates) {
    if (Test-UsablePython $exe) {
        [System.IO.File]::WriteAllText($OutFile, $exe, [System.Text.Encoding]::ASCII)
        exit 0
    }
}

Write-Host "没有找到 Python 3.9 或更高版本，正在下载安装 Python 3.13（只需一次）..."

$arch = $env:PROCESSOR_ARCHITECTURE
if ($arch -eq "ARM64") {
    $name = "python-3.13.17-arm64.exe"
} elseif ($arch -eq "x86") {
    $name = "python-3.13.17.exe"
} else {
    $name = "python-3.13.17-amd64.exe"
}
$url = "https://www.python.org/ftp/python/3.13.17/$name"
$dest = Join-Path $env:TEMP $name
$target = Join-Path $env:LOCALAPPDATA "Programs\Python\Python313"

try {
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path -LiteralPath $curl) {
        & $curl -L --fail --retry 3 --retry-delay 2 -o $dest $url
        if ($LASTEXITCODE -ne 0) { throw "下载失败，退出码 $LASTEXITCODE" }
    } else {
        Invoke-WebRequest -Uri $url -OutFile $dest
    }
    $argList = @(
        "/passive",
        "InstallAllUsers=0",
        "PrependPath=1",
        "Include_pip=1",
        "Include_tcltk=1",
        "Include_test=0",
        "Include_launcher=1",
        "Shortcuts=0",
        "AssociateFiles=0",
        "TargetDir=`"$target`""
    )
    $proc = Start-Process -FilePath $dest -ArgumentList $argList -Wait -PassThru
    if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {
        throw "安装程序退出码 $($proc.ExitCode)"
    }
    $installed = Join-Path $target "python.exe"
    if (-not (Test-UsablePython $installed)) {
        throw "安装结束，但仍无法运行 Python。"
    }
    [System.IO.File]::WriteAllText($OutFile, $installed, [System.Text.Encoding]::ASCII)
    exit 0
} catch {
    Write-Host "没能装上 Python：$($_.Exception.Message)"
    Write-Host "请检查网络后重新双击启动。也可以自己安装 Python 3.9 或更高版本，并勾选 Add python.exe to PATH。"
    Write-Host "https://www.python.org/downloads/windows/"
    exit 1
}
