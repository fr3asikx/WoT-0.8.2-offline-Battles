#requires -version 3
<#
Builds an installable release zip from this repository.

The repository holds the scripts only; the Flash files, icons and navigation grids
live in the published release zips. So a release is: an existing release zip as the
base + the scripts from this repository on top + the launcher.

  tools\make_release.ps1 -BaseZip Offline_Battles_2.1_beta_1.zip -OutZip Offline_Battles_2.2.zip

The result has res_mods\, Offline_Launcher.bat and offhangar_launcher\ at its top
level - the layout the launcher's updater accepts - and is extracted into the game folder.
#>
param(
    [Parameter(Mandatory = $true)][string]$BaseZip,
    [Parameter(Mandatory = $true)][string]$OutZip
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
Add-Type -AssemblyName System.IO.Compression.FileSystem

$repo = Split-Path -Parent $PSScriptRoot
$BaseZip = (Resolve-Path -LiteralPath $BaseZip).Path
$OutZip = [System.IO.Path]::GetFullPath($OutZip)
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ('offh_release_' + [guid]::NewGuid().ToString('N'))

try {
    [System.IO.Compression.ZipFile]::ExtractToDirectory($BaseZip, $stage)
    $mod = Get-ChildItem -LiteralPath (Join-Path $stage 'res_mods') -Directory |
        ForEach-Object { Join-Path $_.FullName 'scripts\client\gui\mods\offhangar' } |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $mod) { throw 'the base zip has no res_mods\<version>\scripts\client\gui\mods\offhangar' }
    $client = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $mod))   # ...\scripts\client

    # 1. the mod package (backup copies of sources stay out of a release)
    $copied = 0
    foreach ($file in (Get-ChildItem -LiteralPath (Join-Path $repo 'offhangar') -Recurse -File | Where-Object { $_.Name -notlike '*.bak_*' -and $_.Extension -ne '.pyc' })) {
        $target = Join-Path $mod $file.FullName.Substring((Join-Path $repo 'offhangar').Length + 1)
        $dir = Split-Path -Parent $target
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        Copy-Item -LiteralPath $file.FullName -Destination $target -Force
        $copied++
    }

    # 2. the bootstrap, at both places the client loads it from
    Copy-Item -LiteralPath (Join-Path $repo 'mod_offhangar.py') -Destination (Join-Path $client 'mod_offhangar.py') -Force
    Copy-Item -LiteralPath (Join-Path $repo 'mod_offhangar.py') -Destination (Join-Path $client 'gui\mods\mod_offhangar.py') -Force

    # 3. stale byte code would win over the fresh sources
    Get-ChildItem -LiteralPath $mod -Recurse -File -Filter '*.pyc' | Remove-Item -Force

    # 4. the developer REPL executes any text sent to 127.0.0.1:2222 inside the game -
    #    it must never be part of a public release
    $repl = Join-Path $client 'gui\mods\mod_replserver.py'
    if (Test-Path -LiteralPath $repl) { Remove-Item -LiteralPath $repl -Force; Write-Host 'removed mod_replserver.py' }

    # 5. somebody's service record: new players would start with it, and extracting the
    #    zip over an older version would replace the player's own
    $record = Join-Path $mod 'offhangar_user\account_stats.json'
    if (Test-Path -LiteralPath $record) { Remove-Item -LiteralPath $record -Force; Write-Host 'removed account_stats.json' }

    # 6. files no player needs: an outdated second copy of the mod that nothing loads,
    #    developer tools and sources, and spare copies of the native library
    $version = Split-Path -Parent (Split-Path -Parent $client)   # ...\res_mods\<version>
    $unused = @(
        (Join-Path $client 'offhangar'),
        (Join-Path $version 'scripts\offhangar_tools'),
        (Join-Path $version 'tools\offline_worker_starter.py'),
        (Join-Path $version 'tools\packed_xml.py'),
        (Join-Path $version 'tools\native_pyd'),
        (Join-Path $mod 'tools\navedit_editor.py'),
        (Join-Path $mod 'tools\render_tactical_map.py'),
        (Join-Path $mod 'native\src'),
        (Join-Path $mod 'offh_mt.pyd')
    )
    $unused += @(Get-ChildItem -LiteralPath (Join-Path $version 'tools\native') -File |
        Where-Object { $_.Name -ne 'offh_math.dll' } | ForEach-Object { $_.FullName })
    foreach ($path in $unused) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
    }
    $native = @(Get-ChildItem -LiteralPath $stage -Recurse -File -Filter 'offh_mt.pyd')
    if ($native.Count -ne 1 -or $native[0].DirectoryName -ne (Join-Path $mod 'native')) { throw 'the release must hold exactly one offh_mt.pyd, in offhangar\native' }

    # 7. the version label of the login page, Russian in the base zip for every player
    foreach ($xml in (Get-ChildItem -LiteralPath (Join-Path $stage 'res_mods') -Recurse -File -Filter 'version.xml')) {
        $text = [System.IO.File]::ReadAllText($xml.FullName) -replace '<version>[^<]*</version>', '<version>(CBT)</version>'
        [System.IO.File]::WriteAllText($xml.FullName, $text, (New-Object System.Text.UTF8Encoding($false)))
    }

    # 8. the launcher
    Copy-Item -LiteralPath (Join-Path $repo 'launcher\Offline_Launcher.bat') -Destination $stage -Force
    Copy-Item -LiteralPath (Join-Path $repo 'launcher\offhangar_launcher') -Destination $stage -Recurse -Force

    if (Test-Path -LiteralPath $OutZip) { Remove-Item -LiteralPath $OutZip -Force }
    # Entry names are written by hand: ZipFile.CreateFromDirectory of Windows PowerShell 5.1
    # stores backslashes, which unzip on Linux (Proton players) turns into file names.
    $archive = [System.IO.Compression.ZipFile]::Open($OutZip, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in (Get-ChildItem -LiteralPath $stage -Recurse -File)) {
            $name = $file.FullName.Substring($stage.Length + 1).Replace('\', '/')
            [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $name, [System.IO.Compression.CompressionLevel]::Optimal)
        }
    } finally { $archive.Dispose() }
    Write-Host ('{0} script files copied over the base; written {1} ({2:N1} MB)' -f $copied, $OutZip, ((Get-Item -LiteralPath $OutZip).Length / 1MB))
} finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
