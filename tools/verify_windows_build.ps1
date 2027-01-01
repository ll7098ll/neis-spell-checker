param()
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$python = Join-Path $PWD ".venv\Scripts\python.exe"
$version = & $python tools\windows_version.py
if ($LASTEXITCODE -ne 0) { throw "프로젝트 버전 확인 실패" }
if ($env:GITHUB_REF_TYPE -eq "tag" -and $env:GITHUB_REF_NAME -cne "v$version") {
    throw "Git 태그와 프로젝트 버전이 다릅니다."
}

# Check the newly built public EXE only. Never run arbitrary downloads here.
$exe = Get-Item -LiteralPath "dist_onefile\학교생활기록부_점검기_v${version}_UI2.exe"
$info = $exe.VersionInfo
if ($info.ProductName -cne "학교생활기록부 점검기" -or
    $info.ProductVersion -cne $version -or $info.FileVersion -cne $version -or
    $info.OriginalFilename -cne $exe.Name -or $info.CompanyName -cne "ll7098ll") {
    throw "실행 파일의 제품명, 버전, 파일명 또는 개발자가 빌드 정보와 다릅니다."
}
& $python tools\package_release.py --inspect-only --exe $exe.FullName
if ($LASTEXITCODE -ne 0) { throw "공개 빌드의 구성 파일 검사 실패" }

$process = Start-Process -FilePath $exe.FullName -ArgumentList "--self-test-gui" -WindowStyle Hidden -PassThru
try {
    if (-not $process.WaitForExit(120000)) {
        $process.Kill($true)
        throw "GUI 자체 시험 시간 초과"
    }
    if ($process.ExitCode -ne 0) { throw "GUI 자체 시험 실패 ($($process.ExitCode))" }
} finally {
    $process.Dispose()
}
Write-Output "검수 완료 $($exe.Name) ($($exe.Length) bytes)"
