param(
    [ValidateSet('Diagnostic', 'Distribution')]
    [string]$BuildProfile = 'Diagnostic',
    [string]$GameDir = '',
    [string]$DotNetPath = '',
    [ValidateRange(1, 999)]
    [int]$CandidateRevision = 1,
    [string]$OutputRoot = '',
    [bool]$SplitOptionalTrainer = $true
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $projectRoot

$appVersion = '2.0.0'
$bridgeVersion = '2.0.0'
$featuresVersion = '2.0.0'
$bepInExVersion = '6.0.0-be.791'

$effectiveSplitTrainer = if ($PSBoundParameters.ContainsKey('SplitOptionalTrainer')) {
    $SplitOptionalTrainer
} else {
    $BuildProfile -eq 'Distribution'
}

function Write-Utf8NoBom {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Content
    )
    $parent = [System.IO.Path]::GetDirectoryName($Path)
    if (-not [string]::IsNullOrWhiteSpace($parent) -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Path, $Content, [System.Text.UTF8Encoding]::new($false))
}

function Get-UpperSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToUpperInvariant()
}

function New-ZipFromDirectory {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDir,
        [Parameter(Mandatory = $true)][string]$DestinationZip,
        [switch]$IncludeBaseDirectory
    )
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $DestinationZip) {
        Remove-Item -LiteralPath $DestinationZip -Force
    }
    $destParent = [System.IO.Path]::GetDirectoryName($DestinationZip)
    if (-not (Test-Path -LiteralPath $destParent)) {
        New-Item -ItemType Directory -Path $destParent -Force | Out-Null
    }
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $SourceDir,
        $DestinationZip,
        [System.IO.Compression.CompressionLevel]::Optimal,
        [bool]$IncludeBaseDirectory,
        [System.Text.UTF8Encoding]::new($false)
    )
}

$buildOutputRoot = $projectRoot
if (-not [string]::IsNullOrWhiteSpace($OutputRoot)) {
    $buildOutputRoot = [System.IO.Path]::GetFullPath($OutputRoot, $projectRoot)
    if (-not $buildOutputRoot.StartsWith(($projectRoot + [System.IO.Path]::DirectorySeparatorChar), [System.StringComparison]::OrdinalIgnoreCase) -or
        (Test-Path -LiteralPath $buildOutputRoot)) {
        throw 'OutputRoot must be a new directory inside the project.'
    }
    $ancestor = [System.IO.DirectoryInfo]::new($buildOutputRoot).Parent
    while ($null -ne $ancestor) {
        if ($ancestor.Exists -and ($ancestor.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "OutputRoot crosses a reparse point: $($ancestor.FullName)"
        }
        $ancestor = $ancestor.Parent
    }
}

$trainerPath = Join-Path $projectRoot 'third_party\LostCastle2SoulStoneTrainer v1.2.exe'
$trainerSha256 = '025FB6CD01E79F9F2D8018BA9BF4FF592DE43EF2A7EDFD2E7A22F3C1842DF645'
$trainerSizeBytes = 72428059L
$goldEditorPath = Join-Path $projectRoot 'third_party\LC2GoldFree.dll'
$goldEditorSha256 = 'BB6FF96AA4AF9BB3521ED93C3A5582E48D5D9CB8C7BAAF5291FA4C3E57647B56'
$communityModsPath = Join-Path $projectRoot 'third_party\community_mods'
$communityCatalogPath = Join-Path $projectRoot 'assets\community_mod_catalog.json'
$runtimeBundlePath = Join-Path $projectRoot 'third_party\lc2_runtime'
$runtimeManifestPath = Join-Path $projectRoot 'assets\lc2_runtime_manifest.json'
$runtimeNoticesPath = Join-Path $projectRoot 'package_assets\运行环境'
$supportAssetsPath = Join-Path $projectRoot 'package_assets\赞助与投喂'
$sevenZipPath = Join-Path $projectRoot 'third_party\7zip'
$sevenZipExeSha256 = '4CD7D776C686427226A151789D2D61F0B2ED2C392148CC4E69C0238362FAFECF'
$sevenZipDllSha256 = '5BD20FB38499D95C39594F41D4781B6181B3304B7F1F4D06B0182F514E7EAA74'

# Trainer binary is required either for bundling (-SplitOptionalTrainer:$false)
# or for emitting the optional companion ZIP in Distribution builds.
$trainerPresent = Test-Path -LiteralPath $trainerPath -PathType Leaf
if (-not $effectiveSplitTrainer -or $BuildProfile -eq 'Distribution') {
    if (-not $trainerPresent) {
        throw 'Missing third-party trainer source (required for bundling or companion pack).'
    }
    if ((Get-Item -LiteralPath $trainerPath).Length -ne $trainerSizeBytes) {
        throw 'Bundled third-party trainer size mismatch.'
    }
    if ((Get-UpperSha256 $trainerPath) -ne $trainerSha256) {
        throw 'Bundled third-party trainer SHA-256 mismatch.'
    }
}

if (-not (Test-Path -LiteralPath $goldEditorPath -PathType Leaf)) {
    throw 'Missing bundled gold editor source.'
}
if ((Get-Item -LiteralPath $goldEditorPath).Length -ne 9216) {
    throw 'Bundled gold editor size mismatch.'
}
if ((Get-UpperSha256 $goldEditorPath) -ne $goldEditorSha256) {
    throw 'Bundled gold editor SHA-256 mismatch.'
}

if (-not (Test-Path -LiteralPath $communityModsPath -PathType Container)) {
    throw 'Missing prepared community MOD payloads.'
}
if (-not (Test-Path -LiteralPath $communityCatalogPath -PathType Leaf)) {
    throw 'Missing community MOD catalog.'
}
$communityCatalog = Get-Content -LiteralPath $communityCatalogPath -Raw -Encoding UTF8 | ConvertFrom-Json
$expectedCommunityFiles = @{}
foreach ($entry in @($communityCatalog.entries)) {
    if ($null -eq $entry.operation -or $entry.operation.bundled -ne $true) {
        continue
    }
    $bundleDir = [string]$entry.operation.bundle_dir
    if ([string]::IsNullOrWhiteSpace($bundleDir)) {
        throw "Bundled community entry '$($entry.id)' is missing bundle_dir."
    }
    $filesProp = $entry.operation.PSObject.Properties['files']
    if ($null -ne $filesProp -and @($filesProp.Value).Count -gt 0) {
        foreach ($fileSpec in @($filesProp.Value)) {
            $rel = ($bundleDir.TrimEnd('/', '\') + '/' + ([string]$fileSpec.path).TrimStart('/', '\')).Replace('\', '/')
            if ($rel.StartsWith('community_mods/', [System.StringComparison]::OrdinalIgnoreCase)) {
                $rel = $rel.Substring('community_mods/'.Length)
            }
            $expectedCommunityFiles[$rel.ToLowerInvariant()] = [pscustomobject]@{
                relative_path = $rel
                size_bytes = [long]$fileSpec.size_bytes
                sha256 = ([string]$fileSpec.sha256).ToUpperInvariant()
            }
        }
    } else {
        $rel = ($bundleDir.TrimEnd('/', '\') + '/' + ([string]$entry.operation.expected_filename)).Replace('\', '/')
        if ($rel.StartsWith('community_mods/', [System.StringComparison]::OrdinalIgnoreCase)) {
            $rel = $rel.Substring('community_mods/'.Length)
        }
        $expectedCommunityFiles[$rel.ToLowerInvariant()] = [pscustomobject]@{
            relative_path = $rel
            size_bytes = [long]$entry.integrity_policy.size_bytes
            sha256 = ([string]$entry.integrity_policy.sha256).ToUpperInvariant()
        }
    }
}
$actualCommunityFiles = @(Get-ChildItem -LiteralPath $communityModsPath -File -Recurse)
if ($expectedCommunityFiles.Count -eq 0 -or $actualCommunityFiles.Count -ne $expectedCommunityFiles.Count) {
    throw "Prepared community MOD payload file count mismatch: actual=$($actualCommunityFiles.Count), expected=$($expectedCommunityFiles.Count)."
}
foreach ($diskFile in $actualCommunityFiles) {
    $rel = $diskFile.FullName.Substring($communityModsPath.Length).TrimStart('\', '/').Replace('\', '/')
    $key = $rel.ToLowerInvariant()
    if (-not $expectedCommunityFiles.ContainsKey($key)) {
        throw "Unexpected file in prepared community MOD payloads: $rel"
    }
    $spec = $expectedCommunityFiles[$key]
    if ($diskFile.Length -ne $spec.size_bytes -or (Get-UpperSha256 $diskFile.FullName) -ne $spec.sha256) {
        throw "Prepared community MOD payload identity mismatch: $rel"
    }
}

$runtimeManifest = Get-Content -LiteralPath $runtimeManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$runtimeArchivePath = Join-Path $runtimeBundlePath $runtimeManifest.runtime_archive.filename
$runtimeBridgePath = Join-Path $runtimeBundlePath $runtimeManifest.bridge.filename
if (-not (Test-Path -LiteralPath $runtimeArchivePath -PathType Leaf) -or
    -not (Test-Path -LiteralPath $runtimeBridgePath -PathType Leaf)) {
    throw 'Missing prepared LC2 HUD/MOD runtime bundle.'
}
if ((Get-Item -LiteralPath $runtimeArchivePath).Length -ne [long]$runtimeManifest.runtime_archive.size_bytes -or
    (Get-UpperSha256 $runtimeArchivePath) -ne ([string]$runtimeManifest.runtime_archive.sha256).ToUpperInvariant()) {
    throw 'Prepared BepInEx runtime archive identity mismatch.'
}
if ((Get-Item -LiteralPath $runtimeBridgePath).Length -ne [long]$runtimeManifest.bridge.size_bytes -or
    (Get-UpperSha256 $runtimeBridgePath) -ne ([string]$runtimeManifest.bridge.sha256).ToUpperInvariant()) {
    throw 'Prepared LC2 Combat Bridge identity mismatch.'
}
$declaredRuntimeCount = [int]$runtimeManifest.runtime_file_count
if ($declaredRuntimeCount -le 0 -or @($runtimeManifest.runtime_files).Count -ne $declaredRuntimeCount) {
    throw 'Prepared BepInEx runtime member count mismatch.'
}
if (-not (Test-Path -LiteralPath (Join-Path $runtimeNoticesPath 'BepInEx-LICENSE.txt') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $runtimeNoticesPath 'README.txt') -PathType Leaf)) {
    throw 'Missing BepInEx runtime notices.'
}

$supportAssetHashes = @{
    '支付宝赞助码.png' = 'F29F4D1E311B0F0723A73C66E7ED49EB1A2C84953963E6AA1159D4E9FE33CABD'
    '微信赞助码.jpg' = 'BF866A996CD110E75CB1D490BEBF270DB05F37F4669892913EDDA2F2D10B1A4C'
    '微信赞助码.png' = 'DF613B6822443E081A2F4376B6DFA01DF11DC9318A55E6EA8A68D23C5EFBFFF4'
    '猫猫1.jpg' = 'F9DBD1606686D054B5CFFA1063E174C715E3B7536654DB41E212019E86ECC04C'
    '猫猫2.jpg' = '0F9C600CF4D2399EBA82179BD2D7EF6631BBF9E9A61344C43BE3819A200169AA'
}
if (-not (Test-Path -LiteralPath $supportAssetsPath -PathType Container) -or
    @(Get-ChildItem -LiteralPath $supportAssetsPath -File).Count -ne 6) {
    throw 'Sponsorship asset set is incomplete.'
}
foreach ($entry in $supportAssetHashes.GetEnumerator()) {
    $assetPath = Join-Path $supportAssetsPath $entry.Key
    if (-not (Test-Path -LiteralPath $assetPath -PathType Leaf) -or
        (Get-UpperSha256 $assetPath) -ne $entry.Value) {
        throw "Sponsorship asset identity mismatch: $($entry.Key)"
    }
}
$supportReadme = Join-Path $supportAssetsPath '赞助说明.txt'
if (-not (Test-Path -LiteralPath $supportReadme -PathType Leaf)) {
    throw 'Missing free sponsorship explanation.'
}
$sevenZipExe = Join-Path $sevenZipPath '7z.exe'
$sevenZipDll = Join-Path $sevenZipPath '7z.dll'
$sevenZipLicense = Join-Path $sevenZipPath 'License.txt'
if (-not (Test-Path -LiteralPath $sevenZipExe -PathType Leaf) -or
    -not (Test-Path -LiteralPath $sevenZipDll -PathType Leaf) -or
    -not (Test-Path -LiteralPath $sevenZipLicense -PathType Leaf)) {
    throw 'Missing bundled 7-Zip components.'
}
if ((Get-UpperSha256 $sevenZipExe) -ne $sevenZipExeSha256 -or
    (Get-UpperSha256 $sevenZipDll) -ne $sevenZipDllSha256) {
    throw 'Bundled 7-Zip identity mismatch.'
}

py -3 .\generate_icon.py
if ($LASTEXITCODE -ne 0) {
    throw "Icon generation failed with exit code $LASTEXITCODE."
}
$excludedReleaseTests = @(
    'test_prepare_lc2_public_catalog.py',
    'test_prepare_lc2_public_runtime.py',
    'test_public_build.py'
)
$releaseTestModules = Get-ChildItem -LiteralPath '.\tests' -File -Filter 'test_*.py' |
    Where-Object { $_.Name -notin $excludedReleaseTests } |
    Sort-Object Name |
    ForEach-Object { 'tests.' + $_.BaseName }
py -3 -m unittest @releaseTestModules -v
if ($LASTEXITCODE -ne 0) {
    throw "Test suite failed with exit code $LASTEXITCODE."
}
py -3 .\keyview.py --self-test
if ($LASTEXITCODE -ne 0) {
    throw "Source self-test failed with exit code $LASTEXITCODE."
}

$profileId = $BuildProfile.ToLowerInvariant()
$profileDefinition = Join-Path $projectRoot "assets\build_profiles\$profileId\build_profile.json"
if (-not (Test-Path -LiteralPath $profileDefinition -PathType Leaf)) {
    throw "Build profile definition is missing: $BuildProfile"
}
$profilePayload = Get-Content -LiteralPath $profileDefinition -Raw -Encoding UTF8 | ConvertFrom-Json
$diagnosticsExpected = $BuildProfile -eq 'Diagnostic'
$profileBooleanFields = @(
    'combat_diagnostics_available',
    'bridge_diagnostics_enabled',
    'default_recording_enabled'
)
foreach ($fieldName in $profileBooleanFields) {
    $fieldProperty = $profilePayload.PSObject.Properties[$fieldName]
    if ($null -eq $fieldProperty -or $fieldProperty.Value -isnot [bool]) {
        throw "Build profile boolean field is invalid: $BuildProfile/$fieldName"
    }
}
if ([int]$profilePayload.schema_version -ne 1 -or
    $profilePayload.profile_id -ne $profileId -or
    $profilePayload.combat_diagnostics_available -ne $diagnosticsExpected -or
    $profilePayload.bridge_diagnostics_enabled -ne $diagnosticsExpected -or
    $profilePayload.default_recording_enabled -ne $diagnosticsExpected) {
    throw "Build profile definition is inconsistent: $BuildProfile"
}

$resolvedDotNetPath = $DotNetPath
if ([string]::IsNullOrWhiteSpace($resolvedDotNetPath)) {
    $bundledDotNet = Join-Path $projectRoot 'artifacts\toolchains\dotnet-sdk-6.0.428\dotnet.exe'
    if (Test-Path -LiteralPath $bundledDotNet -PathType Leaf) {
        $resolvedDotNetPath = $bundledDotNet
    } else {
        $dotnetCommand = Get-Command dotnet -ErrorAction SilentlyContinue
        if ($null -ne $dotnetCommand) {
            $resolvedDotNetPath = $dotnetCommand.Source
        }
    }
}
if ([string]::IsNullOrWhiteSpace($resolvedDotNetPath) -or
    -not (Test-Path -LiteralPath $resolvedDotNetPath -PathType Leaf) -or
    -not @(& $resolvedDotNetPath --list-sdks)) {
    throw 'A .NET 6 SDK is required to build the selected Bridge profile.'
}

$resolvedGameDir = $GameDir
if ([string]::IsNullOrWhiteSpace($resolvedGameDir)) {
    $resolvedGameDir = $env:LC2_GAME_DIR
}
if ([string]::IsNullOrWhiteSpace($resolvedGameDir)) {
    $localSettingsPath = Join-Path $projectRoot 'config\settings.json'
    if (Test-Path -LiteralPath $localSettingsPath -PathType Leaf) {
        $localSettings = Get-Content -LiteralPath $localSettingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $resolvedGameDir = [string]$localSettings.game_path
    }
}
if (-not [string]::IsNullOrWhiteSpace($resolvedGameDir) -and
    [System.IO.Path]::GetExtension($resolvedGameDir)) {
    $resolvedGameDir = Split-Path -Parent $resolvedGameDir
}
if ([string]::IsNullOrWhiteSpace($resolvedGameDir) -or
    -not (Test-Path -LiteralPath (Join-Path $resolvedGameDir 'BepInEx\core\BepInEx.Core.dll') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $resolvedGameDir 'BepInEx\interop\LC2.Core.dll') -PathType Leaf)) {
    throw 'A validated Lost Castle 2 BepInEx/interop directory is required to build Bridge.'
}

$profileStageParent = Join-Path $buildOutputRoot 'build\profile-stage'
$profileStageRoot = Join-Path $profileStageParent $profileId
if (Test-Path -LiteralPath $profileStageRoot) {
    $resolvedStageRoot = (Resolve-Path -LiteralPath $profileStageRoot).Path
    if ([System.IO.Path]::GetDirectoryName($resolvedStageRoot) -ne
        [System.IO.Path]::GetFullPath($profileStageParent)) {
        throw "Refusing to remove unexpected profile stage: $resolvedStageRoot"
    }
    Remove-Item -LiteralPath $resolvedStageRoot -Recurse -Force
}
$stagedAssetsPath = Join-Path $profileStageRoot 'assets'
$stagedRuntimeBundlePath = Join-Path $profileStageRoot 'third_party\lc2_runtime'
$stagedBridgeOutput = Join-Path $profileStageRoot 'bridge'
foreach ($directory in @($stagedAssetsPath, $stagedRuntimeBundlePath, $stagedBridgeOutput)) {
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
}
$bridgeDiagnostics = if ($diagnosticsExpected) { 'true' } else { 'false' }
& $resolvedDotNetPath build '.\game_plugins\LC2CombatBridge\LC2CombatBridge.csproj' `
    -t:Rebuild `
    -c Release `
    "-p:GameDir=$resolvedGameDir" `
    "-p:CombatDiagnostics=$bridgeDiagnostics" `
    --output $stagedBridgeOutput `
    --nologo
if ($LASTEXITCODE -ne 0) {
    throw "Bridge $BuildProfile build failed with exit code $LASTEXITCODE."
}
$stagedBridgeSource = Join-Path $stagedBridgeOutput 'LC2CombatBridge.dll'
py -3 .\tools\verify_lc2_bridge_profile.py `
    --bridge $stagedBridgeSource `
    --profile $profileId
if ($LASTEXITCODE -ne 0) {
    throw "Bridge $BuildProfile profile verification failed with exit code $LASTEXITCODE."
}

Copy-Item -LiteralPath $runtimeArchivePath -Destination $stagedRuntimeBundlePath
$stagedBridgePath = Join-Path $stagedRuntimeBundlePath 'LC2CombatBridge.dll'
Copy-Item -LiteralPath $stagedBridgeSource -Destination $stagedBridgePath
$stagedFeaturesOutput = Join-Path $profileStageRoot 'features'
& $resolvedDotNetPath build '.\game_plugins\LC2ToolboxFeatures\LC2ToolboxFeatures.csproj' `
    -t:Rebuild `
    -c Release `
    "-p:GameDir=$resolvedGameDir" `
    --output $stagedFeaturesOutput `
    --nologo
if ($LASTEXITCODE -ne 0) {
    throw "Toolbox feature component build failed with exit code $LASTEXITCODE."
}
$stagedFeaturesPath = Join-Path $stagedRuntimeBundlePath 'LC2ToolboxFeatures.dll'
Copy-Item -LiteralPath (Join-Path $stagedFeaturesOutput 'LC2ToolboxFeatures.dll') -Destination $stagedFeaturesPath

$stagedManifest = Get-Content -LiteralPath $runtimeManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$stagedManifest.runtime_version = "BepInEx $bepInExVersion + LC2CombatBridge $bridgeVersion + LC2ToolboxFeatures $featuresVersion"
$stagedManifest.bridge.size_bytes = (Get-Item -LiteralPath $stagedBridgePath).Length
$stagedManifest.bridge.sha256 = Get-UpperSha256 $stagedBridgePath
$stagedManifest.features.size_bytes = (Get-Item -LiteralPath $stagedFeaturesPath).Length
$stagedManifest.features.sha256 = Get-UpperSha256 $stagedFeaturesPath
if ($null -eq $stagedManifest.PSObject.Properties['build_profile']) {
    $stagedManifest | Add-Member -NotePropertyName build_profile -NotePropertyValue $profileId
} else {
    $stagedManifest.build_profile = $profileId
}
if ($null -eq $stagedManifest.bridge.PSObject.Properties['diagnostics_enabled']) {
    $stagedManifest.bridge | Add-Member `
        -NotePropertyName diagnostics_enabled `
        -NotePropertyValue $diagnosticsExpected
} else {
    $stagedManifest.bridge.diagnostics_enabled = $diagnosticsExpected
}
$stagedManifestPath = Join-Path $stagedAssetsPath 'lc2_runtime_manifest.json'
Write-Utf8NoBom -Path $stagedManifestPath -Content ($stagedManifest | ConvertTo-Json -Depth 100)

$stagedProfilePath = Join-Path $stagedAssetsPath 'build_profile.json'
if ($diagnosticsExpected) {
    if ($null -eq $profilePayload.PSObject.Properties['candidate_revision']) {
        $profilePayload | Add-Member -NotePropertyName candidate_revision -NotePropertyValue $CandidateRevision
    } else {
        $profilePayload.candidate_revision = $CandidateRevision
    }
}
Write-Utf8NoBom -Path $stagedProfilePath -Content ($profilePayload | ConvertTo-Json -Depth 10)

$pyInstallerArgs = @(
    '-m', 'PyInstaller',
    '--noconfirm',
    '--clean',
    '--onedir',
    '--windowed',
    '--workpath', (Join-Path $buildOutputRoot 'build\pyinstaller'),
    '--distpath', (Join-Path $buildOutputRoot 'dist'),
    '--specpath', (Join-Path $buildOutputRoot 'build'),
    '--name', '失落城堡2工具箱',
    '--icon', (Join-Path $projectRoot 'assets\keyview.ico'),
    '--version-file', (Join-Path $projectRoot 'version_info.txt'),
    '--collect-data', 'rfc3987_syntax',
    '--add-data', "$(Join-Path $projectRoot 'assets\combat_sources.json');assets",
    '--add-data', "$(Join-Path $projectRoot 'assets\game_locations.json');assets",
    '--add-data', "$(Join-Path $projectRoot 'assets\mod_catalog.json');assets",
    '--add-data', "$(Join-Path $projectRoot 'assets\community_mod_catalog.json');assets",
    '--add-data', "$stagedManifestPath;assets",
    '--add-data', "$(Join-Path $projectRoot 'assets\keyview.ico');assets",
    '--add-data', "$stagedProfilePath;assets",
    '--add-data', "$(Join-Path $projectRoot 'contracts\combat_event.schema.json');contracts",
    '--add-data', "$goldEditorPath;third_party",
    '--add-data', "$communityModsPath;third_party/community_mods",
    '--add-data', "$stagedRuntimeBundlePath;third_party/lc2_runtime",
    '--add-data', "$sevenZipPath;third_party/7zip"
)
if (-not $effectiveSplitTrainer) {
    $pyInstallerArgs += @('--add-data', "$trainerPath;third_party")
}
$pyInstallerArgs += (Join-Path $projectRoot 'keyview.py')

py -3 @pyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

$packageParent = Join-Path $buildOutputRoot 'package'
$packageName = if ($BuildProfile -eq 'Diagnostic') {
    "失落城堡2工具箱2.0.0-诊断候选-r$CandidateRevision"
} else {
    '失落城堡2工具箱2.0.0-实时数值监测+一键MOD安装'
}
$packageRoot = Join-Path $packageParent $packageName
if (Test-Path -LiteralPath $packageRoot) {
    $resolvedPackageRoot = (Resolve-Path -LiteralPath $packageRoot).Path
    $expectedPackageRoot = [System.IO.Path]::GetFullPath($packageRoot)
    if ($resolvedPackageRoot -ne $expectedPackageRoot -or
        [System.IO.Path]::GetDirectoryName($resolvedPackageRoot) -ne [System.IO.Path]::GetFullPath($packageParent)) {
        throw "Refusing to remove unexpected package path: $resolvedPackageRoot"
    }
    Remove-Item -LiteralPath $resolvedPackageRoot -Recurse -Force
}
$packageConfig = Join-Path $packageRoot 'config'
$packageModules = Join-Path $packageRoot 'modules'
$packageUserMods = Join-Path $packageRoot '用户MOD'
$packageSupport = Join-Path $packageRoot '赞助与投喂'
$packageRuntimeNotices = Join-Path $packageRoot '运行环境'
foreach ($directory in @($packageRoot, $packageConfig, $packageModules, $packageUserMods, $packageSupport, $packageRuntimeNotices)) {
    if (-not (Test-Path -LiteralPath $directory)) {
        New-Item -ItemType Directory -Path $directory | Out-Null
    }
}
$runtimeRoot = Join-Path $buildOutputRoot 'dist\失落城堡2工具箱'
Get-ChildItem -LiteralPath $runtimeRoot -Force | Copy-Item -Destination $packageRoot -Recurse -Force
Copy-Item -LiteralPath '.\package_assets\使用说明.txt' -Destination $packageRoot -Force
Copy-Item -LiteralPath '.\package_assets\2.0.0更新说明.txt' -Destination (Join-Path $packageRoot '更新说明.txt') -Force
Copy-Item -LiteralPath '.\package_assets\2.0.0群公告.txt' -Destination (Join-Path $packageRoot '群公告.txt') -Force
if ($diagnosticsExpected) {
    $diagNotice = @"
失落城堡2工具箱 $appVersion-r$CandidateRevision · 诊断内测版

本包用于恢复与新版本验证，尚未作为正式分享版发布。
对局事件记录默认开启，可在战斗统计页关闭；支持诊断另保留有界异常样本与消费状态。
Mini 显示“数据有缺口”时，已采集数据仅供参考；连接恢复后会继续采集，缺失历史不会补造。
测试发现问题时，请导出诊断并说明时间、实际房间及表现。
诊断候选仅供内测；群分享请使用正式发布包。
"@
    Write-Utf8NoBom -Path (Join-Path $packageRoot '诊断内测说明.txt') -Content $diagNotice
}
Copy-Item -LiteralPath '.\package_assets\MOD自动添加说明.txt' -Destination $packageRoot -Force
Copy-Item -LiteralPath '.\LICENSE' -Destination $packageRoot -Force
Copy-Item -LiteralPath '.\THIRD_PARTY_NOTICES.md' -Destination $packageRoot -Force
Copy-Item -LiteralPath '.\package_assets\用户MOD\请把MOD放到这里.txt' -Destination $packageUserMods -Force
Copy-Item -LiteralPath '.\package_assets\modules.README.txt' -Destination (Join-Path $packageModules 'README.txt') -Force
# Keep the JPG original in source; ship only the PNG used by the support popup.
Get-ChildItem -LiteralPath $supportAssetsPath -File | Where-Object { $_.Name -ne '微信赞助码.jpg' } | Copy-Item -Destination $packageSupport -Force
Get-ChildItem -LiteralPath $runtimeNoticesPath -File | Copy-Item -Destination $packageRuntimeNotices -Force
if (-not (Test-Path -LiteralPath (Join-Path $packageRoot 'LICENSE') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $packageRoot 'THIRD_PARTY_NOTICES.md') -PathType Leaf)) {
    throw 'Packaged license or third-party notices are missing.'
}
if ($effectiveSplitTrainer) {
    $unexpectedTrainer = Join-Path $packageRoot '_internal\third_party\LostCastle2SoulStoneTrainer v1.2.exe'
    if (Test-Path -LiteralPath $unexpectedTrainer) {
        throw 'Split-trainer slim package unexpectedly contains LostCastle2SoulStoneTrainer v1.2.exe.'
    }
}

py -3 .\tools\verify_packaged_runtime.py --package $packageRoot
if ($LASTEXITCODE -ne 0) {
    throw "Packaged runtime/profile verification failed with exit code $LASTEXITCODE."
}

if ($BuildProfile -eq 'Distribution' -and $effectiveSplitTrainer) {
    $shareDir = Join-Path $packageParent "失落城堡2工具箱$appVersion-群分享"
    if (Test-Path -LiteralPath $shareDir) {
        $resolvedShareDir = (Resolve-Path -LiteralPath $shareDir).Path
        if ([System.IO.Path]::GetDirectoryName($resolvedShareDir) -ne [System.IO.Path]::GetFullPath($packageParent)) {
            throw "Refusing to remove unexpected share directory: $resolvedShareDir"
        }
        Remove-Item -LiteralPath $resolvedShareDir -Recurse -Force
    }
    New-Item -ItemType Directory -Path $shareDir -Force | Out-Null

    $mainZipName = "$packageName.zip"
    $mainZipPath = Join-Path $shareDir $mainZipName
    New-ZipFromDirectory -SourceDir $packageRoot -DestinationZip $mainZipPath -IncludeBaseDirectory

    $companionStageRoot = Join-Path $profileStageRoot 'optional-trainer-companion'
    if (Test-Path -LiteralPath $companionStageRoot) {
        Remove-Item -LiteralPath $companionStageRoot -Recurse -Force
    }
    $companionThirdPartyDir = Join-Path $companionStageRoot '_internal\third_party'
    New-Item -ItemType Directory -Path $companionThirdPartyDir -Force | Out-Null
    Copy-Item -LiteralPath $trainerPath -Destination (Join-Path $companionThirdPartyDir 'LostCastle2SoulStoneTrainer v1.2.exe') -Force
    $companionReadme = @"
失落城堡2工具箱 $appVersion · 可选灵魂石修改器扩展包（约 72 MB）

本扩展包包含：
- _internal\third_party\LostCastle2SoulStoneTrainer v1.2.exe（作者：恨你不见）

为什么拆分为可选包？
主工具箱已内置 2.0 精选 MOD 库、内置血条/画质/视野模块与 BepInEx 6.0.0-be.791，拆出 72 MB 修改器后主包约 70 MB，更便于群文件下载与保存。

一步安装方法（任选其一）：
1. 推荐：将本压缩包直接解压到“失落城堡2工具箱$appVersion-实时数值监测+一键MOD安装”文件夹内（与“失落城堡2工具箱.exe”同级），使文件落到 `_internal\third_party\LostCastle2SoulStoneTrainer v1.2.exe`，重新打开工具箱即可在 MOD 中心一键配置与启动。
2. 或者：解压任意位置后，在工具箱 MOD 中心选择“灵魂石修改器”，点击配置/安装并手动选中 `LostCastle2SoulStoneTrainer v1.2.exe`。

校验信息：
- 文件大小：72,428,059 字节
- SHA-256：$trainerSha256
"@
    Write-Utf8NoBom -Path (Join-Path $companionStageRoot '可选灵魂石修改器扩展包-一步安装说明.txt') -Content $companionReadme

    $companionZipName = "失落城堡2工具箱$appVersion-可选灵魂石修改器扩展包.zip"
    $companionZipPath = Join-Path $shareDir $companionZipName
    New-ZipFromDirectory -SourceDir $companionStageRoot -DestinationZip $companionZipPath

    Copy-Item -LiteralPath '.\package_assets\2.0.0更新说明.txt' -Destination (Join-Path $shareDir '2.0.0更新说明.txt') -Force
    Copy-Item -LiteralPath '.\package_assets\2.0.0群公告.txt' -Destination (Join-Path $shareDir '2.0.0群公告.txt') -Force

    $mainZipHash = (Get-UpperSha256 $mainZipPath).ToLowerInvariant()
    $companionZipHash = (Get-UpperSha256 $companionZipPath).ToLowerInvariant()
    $shaSums = @(
        "$mainZipHash  $mainZipName",
        "$companionZipHash  $companionZipName"
    ) -join "`n"
    Write-Utf8NoBom -Path (Join-Path $shareDir 'SHA256SUMS.txt') -Content ($shaSums + "`n")
}

Write-Output $packageRoot
