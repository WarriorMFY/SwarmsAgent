# Install Android build toolchain from China mirrors (no Android Studio, no VPN).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File setup-env.ps1 -Phase all
#        -Phase jdk|sdk|gradle|env|avd|all
param(
    [ValidateSet('jdk', 'sdk', 'gradle', 'env', 'avd', 'all')]
    [string]$Phase = 'all'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = 'E:\AITools\AndroidDev'
$SdkDir = Join-Path $Root 'sdk'
$JdkDir = Join-Path $Root 'jdk21'
$GradleHome = Join-Path $Root 'gradle-8.14.3'
$GradleUserHome = Join-Path $Root 'gradle-home'
$AvdName = 'voice_agent_api36'

function Ensure-Jdk {
    if (Test-Path (Join-Path $JdkDir 'bin\java.exe')) {
        Write-Host "[jdk] already installed: $JdkDir"
        return
    }
    New-Item -ItemType Directory -Force -Path $Root | Out-Null
    $zip = Join-Path $Root 'jdk21.zip'
    $url = 'https://mirrors.tuna.tsinghua.edu.cn/Adoptium/21/jdk/x64/windows/OpenJDK21U-jdk_x64_windows_hotspot_21.0.13.1_2.zip'
    Write-Host "[jdk] download $url"
    Invoke-WebRequest $url -OutFile $zip -TimeoutSec 3600
    Write-Host ("[jdk] downloaded {0} MB" -f [math]::Round((Get-Item $zip).Length / 1MB, 0))
    Expand-Archive $zip -DestinationPath $Root -Force
    $dir = Get-ChildItem $Root -Directory | Where-Object { $_.Name -like 'jdk-21*' } | Select-Object -First 1
    if ($dir -and -not (Test-Path $JdkDir)) { Rename-Item $dir.FullName 'jdk21' -Force }
    Remove-Item $zip -Force
    & (Join-Path $JdkDir 'bin\java.exe') -version 2>&1 | ForEach-Object { Write-Host "[jdk] $_" }
}

function Ensure-Sdk {
    if (-not (Test-Path (Join-Path $JdkDir 'bin\java.exe'))) { throw 'JDK missing, run -Phase jdk first' }
    $env:JAVA_HOME = $JdkDir
    $sdkManager = Join-Path $SdkDir 'cmdline-tools\latest\bin\sdkmanager.bat'

    if (-not (Test-Path $sdkManager)) {
        $zip = Join-Path $Root 'cmdline-tools.zip'
        $url = 'https://mirrors.cloud.tencent.com/AndroidSDK/commandlinetools-win-11076708_latest.zip'
        Write-Host "[sdk] download $url"
        Invoke-WebRequest $url -OutFile $zip -TimeoutSec 3600
        $tmp = Join-Path $Root '_ct'
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        Expand-Archive $zip -DestinationPath $tmp -Force
        New-Item -ItemType Directory -Force -Path (Join-Path $SdkDir 'cmdline-tools') | Out-Null
        Move-Item (Join-Path $tmp 'cmdline-tools') (Join-Path $SdkDir 'cmdline-tools\latest') -Force
        Remove-Item $tmp -Recurse -Force
        Remove-Item $zip -Force
        Write-Host '[sdk] cmdline-tools ready'
    }

    Write-Host '[sdk] accept licenses'
    $answers = 1..300 | ForEach-Object { 'y' }
    $answers | & $sdkManager --sdk_root=$SdkDir --licenses 2>&1 | Select-Object -Last 3

    Write-Host '[sdk] install platform-tools / platforms;android-36 / build-tools;36.0.0 / emulator / system-image'
    & $sdkManager --sdk_root=$SdkDir 'platform-tools' 'platforms;android-36' 'build-tools;36.0.0' 'emulator' 'system-images;android-36;google_apis;x86_64' 2>&1 | Select-Object -Last 12
}

function Ensure-Gradle {
    $gradleBat = Join-Path $GradleHome 'bin\gradle.bat'
    if (-not (Test-Path $gradleBat)) {
        $zip = Join-Path $Root 'gradle.zip'
        $url = 'https://repo.huaweicloud.com/gradle/gradle-8.14.3-bin.zip'
        Write-Host "[gradle] download $url"
        Invoke-WebRequest $url -OutFile $zip -TimeoutSec 3600
        Expand-Archive $zip -DestinationPath $Root -Force
        Remove-Item $zip -Force
    }
    Write-Host "[gradle] $gradleBat"
    New-Item -ItemType Directory -Force -Path $GradleUserHome | Out-Null
    [Environment]::SetEnvironmentVariable('GRADLE_USER_HOME', $GradleUserHome, 'User')
    Write-Host "[gradle] GRADLE_USER_HOME=$GradleUserHome"
}

function Ensure-Avd {
    $avdManager = Join-Path $SdkDir 'cmdline-tools\latest\bin\avdmanager.bat'
    $emulator = Join-Path $SdkDir 'emulator\emulator.exe'
    if (-not (Test-Path $avdManager) -or -not (Test-Path $emulator)) { throw 'emulator/avdmanager missing, run -Phase sdk first' }
    $env:JAVA_HOME = $JdkDir
    $env:ANDROID_HOME = $SdkDir
    & $emulator -accel-check
    $existing = & $avdManager list avd 2>&1 | Out-String
    if ($existing -match [regex]::Escape($AvdName)) {
        Write-Host "[avd] already exists: $AvdName"
        return
    }
    Write-Host "[avd] create $AvdName"
    'no' | & $avdManager create avd -n $AvdName -k 'system-images;android-36;google_apis;x86_64' -d 'pixel_6' --force
    $ini = Join-Path $env:USERPROFILE ".android\avd\$AvdName.avd\config.ini"
    if (Test-Path $ini) {
        Add-Content $ini "`nhw.keyboard=yes`nhw.gpu.mode=auto`ndisk.dataPartition.size=4096M`nvm.heapSize=512"
    }
}

function Set-Env {
    $paths = @(
        (Join-Path $JdkDir 'bin'),
        (Join-Path $GradleHome 'bin'),
        (Join-Path $SdkDir 'platform-tools'),
        (Join-Path $SdkDir 'cmdline-tools\latest\bin'),
        (Join-Path $SdkDir 'emulator')
    )
    [Environment]::SetEnvironmentVariable('JAVA_HOME', $JdkDir, 'User')
    [Environment]::SetEnvironmentVariable('ANDROID_HOME', $SdkDir, 'User')
    [Environment]::SetEnvironmentVariable('ANDROID_SDK_ROOT', $SdkDir, 'User')
    [Environment]::SetEnvironmentVariable('GRADLE_USER_HOME', $GradleUserHome, 'User')

    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = @()
    if ($userPath) { $parts = $userPath.Split(';') | Where-Object { $_ } }
    foreach ($p in $paths) {
        if ($parts -notcontains $p) { $parts = @($p) + $parts }
    }
    [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
    Write-Host '[env] JAVA_HOME / ANDROID_HOME / Path written to user env (open new terminal)'
}

switch ($Phase) {
    'jdk' { Ensure-Jdk }
    'sdk' { Ensure-Sdk }
    'gradle' { Ensure-Gradle }
    'env' { Set-Env }
    'avd' { Ensure-Avd }
    'all' { Ensure-Jdk; Ensure-Sdk; Ensure-Gradle; Set-Env; Ensure-Avd }
}
Write-Host "[done] phase=$Phase"
