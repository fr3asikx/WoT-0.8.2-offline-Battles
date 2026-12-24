#requires -version 3
<#
Offline Battles launcher (issue #3): pick the battle setup from drop-down lists,
update the mod from GitHub releases, verify/repair files, factory reset.

Lives in <game>\offhangar_launcher\ and is started by <game>\Offline_Launcher.bat.
It only ever writes inside the game folder:
  offhangar_user\config.json   - the options the mod reads (other keys are kept)
  offhangar_backup\            - mod backup, file hashes, downloaded release
  res_mods\                    - on update / repair / factory reset

  -GameDir <path>  use another game folder (default: parent of this script)
  -SelfTest        run the built-in checks against a temporary fake game folder
  -RenderTo <png>  draw the window into a picture instead of showing it (docs, UI check)
#>
param(
    [string]$GameDir = '',
    [switch]$SelfTest,
    [string]$RenderTo = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$RepoApi = 'https://api.github.com/repos/fr3asikx/WoT-0.8.2-offline-Battles/releases'
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.IO.Compression.FileSystem

if (-not $GameDir) { $GameDir = Split-Path -Parent $PSScriptRoot }
$GameDir = [System.IO.Path]::GetFullPath($GameDir)

# Top-level entries a release zip may write. Anything else in a zip is refused.
$ZipAllowedRoots = @('res_mods', 'offhangar_launcher', 'Offline_Launcher.bat')

# id -> display name; the id is what the mod's force_map expects.
$Maps = [ordered]@{
    '01_karelia' = 'Karelia'; '02_malinovka' = 'Malinovka'; '03_campania' = 'Province'
    '04_himmelsdorf' = 'Himmelsdorf'; '05_prohorovka' = 'Prokhorovka'; '06_ensk' = 'Ensk'
    '07_lakeville' = 'Lakeville'; '08_ruinberg' = 'Ruinberg'; '10_hills' = 'Mines'
    '11_murovanka' = 'Murovanka'; '13_erlenberg' = 'Erlenberg'; '14_siegfried_line' = 'Siegfried Line'
    '15_komarin' = 'Komarin'; '17_munchen' = 'Widepark'; '18_cliff' = 'Cliff'
    '19_monastery' = 'Abbey'; '22_slough' = 'Swamp'; '23_westfeld' = 'Westfield'
    '28_desert' = 'Sand River'; '29_el_hallouf' = 'El Halluf'; '31_airfield' = 'Airfield'
    '33_fjord' = 'Fjords'; '34_redshire' = 'Redshire'; '35_steppes' = 'Steppes'
    '36_fishing_bay' = 'Fisherman''s Bay'; '37_caucasus' = 'Mountain Pass'; '38_mannerheim_line' = 'Arctic Region'
    '39_crimea' = 'South Coast'; '42_north_america' = 'Port'; '44_north_america' = 'Live Oaks'
    '45_north_america' = 'Highway'; '47_canada_a' = 'Serene Coast'; '51_asia' = 'Dragon Ridge'
}

# ---- paths --------------------------------------------------------------------

function Get-ModVersionDir([string]$game) {
    # The mod also runs in other 0.8.x clients; use the folder that holds it.
    $root = Join-Path $game 'res_mods'
    if (Test-Path -LiteralPath $root) {
        foreach ($dir in (Get-ChildItem -LiteralPath $root -Directory | Where-Object { $_.Name -like '0.8.*' } | Sort-Object Name)) {
            if (Test-Path -LiteralPath (Join-Path $dir.FullName 'scripts\client\gui\mods\offhangar')) { return $dir.Name }
        }
    }
    return '0.8.2'
}

function Get-Paths([string]$game) {
    $ver = Get-ModVersionDir $game
    $mods = Join-Path $game ('res_mods\' + $ver)
    return [pscustomobject]@{
        Game      = $game
        Exe       = Join-Path $game 'WorldOfTanks.exe'
        ModsRoot  = $mods
        ModDir    = Join-Path $mods 'scripts\client\gui\mods\offhangar'
        Presets   = Join-Path $mods 'scripts\client\gui\mods\offhangar\presets'
        UserDir   = Join-Path $game 'offhangar_user'
        UserCfg   = Join-Path $game 'offhangar_user\config.json'
        Backup    = Join-Path $game 'offhangar_backup'
        ModCopy   = Join-Path $game 'offhangar_backup\res_mods_good'
        Manifest  = Join-Path $game 'offhangar_backup\manifest.json'
        State     = Join-Path $game 'offhangar_backup\launcher_state.json'
        Downloads = Join-Path $game 'offhangar_backup\downloads'
    }
}

# ---- json helpers ---------------------------------------------------------------

function Read-JsonFile([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    $text = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
    if (-not $text.Trim()) { return $null }
    return ($text | ConvertFrom-Json)
}

function Write-JsonFile([string]$path, $data) {
    $dir = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    # temp file + move: a crash mid-write must not leave half a config behind
    $tmp = $path + '.tmp'
    [System.IO.File]::WriteAllText($tmp, ($data | ConvertTo-Json -Depth 20), $Utf8NoBom)
    if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    Move-Item -LiteralPath $tmp -Destination $path
}

function Set-Prop($obj, [string]$name, $value) {
    if ($obj.PSObject.Properties[$name]) { $obj.$name = $value }
    else { $obj | Add-Member -NotePropertyName $name -NotePropertyValue $value }
}

function Get-Prop($obj, [string]$name, $default) {
    if ($null -ne $obj -and $obj.PSObject.Properties[$name] -and $null -ne $obj.$name) { return $obj.$name }
    return $default
}

# ---- mod options ------------------------------------------------------------------

function Read-UserConfig($paths) {
    $cfg = $null
    try { $cfg = Read-JsonFile $paths.UserCfg } catch { $cfg = $null }
    if ($null -eq $cfg -or $cfg -isnot [pscustomobject]) { $cfg = [pscustomobject]@{} }
    return $cfg
}

function Save-UserConfig($paths, [hashtable]$options) {
    # Only the launcher's own keys are touched; whatever else the player put into
    # config.json by hand stays as it is.
    $cfg = Read-UserConfig $paths
    foreach ($key in $options.Keys) { Set-Prop $cfg $key $options[$key] }
    Write-JsonFile $paths.UserCfg $cfg
}

function Get-Presets($paths, [string]$lang) {
    $list = @()
    if (Test-Path -LiteralPath $paths.Presets) {
        foreach ($file in (Get-ChildItem -LiteralPath $paths.Presets -Filter '*.json' | Sort-Object Name)) {
            try {
                $data = Read-JsonFile $file.FullName
                $title = Get-Prop (Get-Prop $data 'title' $null) $lang (Get-Prop (Get-Prop $data 'title' $null) 'en' $file.BaseName)
                $text = Get-Prop (Get-Prop $data 'description' $null) $lang (Get-Prop (Get-Prop $data 'description' $null) 'en' '')
                $list += [pscustomobject]@{ Id = $file.BaseName.ToLowerInvariant(); Title = [string]$title; Description = [string]$text }
            } catch { }
        }
    }
    return ,$list
}

# entries of the drop-down lists; also used by the self test
function New-Item2([string]$text, $value) { return [pscustomobject]@{ Text = $text; Value = $value } }
function Find-Index([object[]]$items, $value) {
    # compared as values, not as text: a literal 1.0 reads '1.0', the same number from the config '1'
    for ($i = 0; $i -lt $items.Count; $i++) { if ($items[$i].Value -eq $value) { return $i } }
    return 0
}

# ---- file hashes ------------------------------------------------------------------

function Get-FileSha256([string]$path, [scriptblock]$tick = $null) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($path)
    try {
        $buffer = New-Object byte[] (4MB)
        while (($read = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
            [void]$sha.TransformBlock($buffer, 0, $read, $null, 0)
            if ($tick) { & $tick $read }
        }
        [void]$sha.TransformFinalBlock($buffer, 0, 0)
        return ([System.BitConverter]::ToString($sha.Hash) -replace '-', '').ToLowerInvariant()
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Get-TrackedFiles($paths) {
    # Game data and the mod. Logs, the player's profile and our own backups change
    # all the time and are not part of the check.
    $files = @()
    foreach ($name in @('res', 'res_bw', 'res_mods')) {
        $dir = Join-Path $paths.Game $name
        if (Test-Path -LiteralPath $dir) {
            $files += Get-ChildItem -LiteralPath $dir -Recurse -File -Force | Where-Object { $_.Extension -ne '.pyc' }
        }
    }
    $files += Get-ChildItem -LiteralPath $paths.Game -File -Force | Where-Object { $_.Extension -in '.exe', '.dll' -or $_.Name -eq 'paths.xml' }
    return ,$files
}

function Get-RelativePath([string]$root, [string]$full) {
    return $full.Substring($root.TrimEnd('\').Length + 1)
}

function New-Manifest($paths, [scriptblock]$tick = $null) {
    $entries = [ordered]@{}
    foreach ($file in (Get-TrackedFiles $paths)) {
        $entries[(Get-RelativePath $paths.Game $file.FullName)] = [ordered]@{
            size = $file.Length
            sha256 = (Get-FileSha256 $file.FullName $tick)
        }
    }
    return $entries
}

function Compare-Manifest($paths, $manifest, [scriptblock]$tick = $null) {
    # -> list of {Path, Problem} for files that are missing or whose content changed
    $problems = @()
    foreach ($prop in $manifest.PSObject.Properties) {
        $full = Join-Path $paths.Game $prop.Name
        if (-not (Test-Path -LiteralPath $full)) {
            $problems += [pscustomobject]@{ Path = $prop.Name; Problem = 'missing' }
            continue
        }
        $info = Get-Item -LiteralPath $full -Force
        if ($info.Length -ne [long]$prop.Value.size) {
            $problems += [pscustomobject]@{ Path = $prop.Name; Problem = 'size' }
            if ($tick) { & $tick $info.Length }
        } elseif ((Get-FileSha256 $full $tick) -ne [string]$prop.Value.sha256) {
            $problems += [pscustomobject]@{ Path = $prop.Name; Problem = 'content' }
        }
    }
    return ,$problems
}

function Save-ModBackup($paths, [scriptblock]$tick = $null) {
    # A full copy of res_mods (the mod is ~160 MB) plus hashes of the whole game.
    if (Test-Path -LiteralPath $paths.ModCopy) { Remove-Item -LiteralPath $paths.ModCopy -Recurse -Force }
    New-Item -ItemType Directory -Path $paths.ModCopy -Force | Out-Null
    $source = Join-Path $paths.Game 'res_mods'
    if (Test-Path -LiteralPath $source) {
        Copy-Item -Path (Join-Path $source '*') -Destination $paths.ModCopy -Recurse -Force
    }
    $manifest = New-Manifest $paths $tick
    Write-JsonFile $paths.Manifest $manifest
    return $manifest.Count
}

function Restore-FromBackup($paths, $problems) {
    # Mod files come back from the local copy; game data has no local copy.
    $restored = @()
    $lost = @()
    foreach ($item in $problems) {
        $copy = $null
        if ($item.Path -like 'res_mods\*') { $copy = Join-Path $paths.ModCopy $item.Path.Substring(9) }
        if ($copy -and (Test-Path -LiteralPath $copy)) {
            $target = Join-Path $paths.Game $item.Path
            $dir = Split-Path -Parent $target
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            Copy-Item -LiteralPath $copy -Destination $target -Force
            $restored += $item.Path
        } else {
            $lost += $item.Path
        }
    }
    return [pscustomobject]@{ Restored = $restored; Lost = $lost }
}

# ---- release zip ------------------------------------------------------------------

function Test-ZipEntryName([string]$name) {
    # True when the entry may be written below the game folder.
    $clean = $name.Replace('\', '/')
    if (-not $clean -or $clean.StartsWith('/') -or $clean.Contains(':')) { return $false }
    $parts = $clean.Split('/')
    if ($parts -contains '..') { return $false }
    return ($ZipAllowedRoots -contains $parts[0])
}

function Expand-ModZip([string]$zipPath, $paths, [scriptblock]$tick = $null) {
    # Validates every entry first, then extracts. Returns the number of files written.
    $zip = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        $hasMod = $false
        foreach ($entry in $zip.Entries) {
            if (-not (Test-ZipEntryName $entry.FullName)) { throw ('unexpected entry in the archive: ' + $entry.FullName) }
            if ($entry.FullName.Replace('\', '/') -like 'res_mods/*/scripts/client/gui/mods/offhangar/*') { $hasMod = $true }
        }
        if (-not $hasMod) { throw 'the archive does not contain the mod (res_mods\<version>\scripts\client\gui\mods\offhangar)' }
        $root = $paths.Game.TrimEnd('\') + '\'
        $count = 0
        foreach ($entry in $zip.Entries) {
            if ($entry.FullName.EndsWith('/') -or $entry.FullName.EndsWith('\')) { continue }
            $target = [System.IO.Path]::GetFullPath((Join-Path $paths.Game $entry.FullName))
            if (-not $target.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) { throw ('entry leaves the game folder: ' + $entry.FullName) }
            $dir = Split-Path -Parent $target
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
            $count++
            if ($tick) { & $tick $entry.Length }
        }
        return $count
    } finally {
        $zip.Dispose()
    }
}

function Move-ModsAside($paths, [string]$label) {
    # The old res_mods is moved, never deleted: it is the undo of an update or reset.
    $source = Join-Path $paths.Game 'res_mods'
    if (-not (Test-Path -LiteralPath $source)) { return $null }
    if (-not (Test-Path -LiteralPath $paths.Backup)) { New-Item -ItemType Directory -Path $paths.Backup -Force | Out-Null }
    $target = Join-Path $paths.Backup ('res_mods_' + $label + '_' + (Get-Date -Format 'yyyyMMdd_HHmmss'))
    Move-Item -LiteralPath $source -Destination $target
    return $target
}

function Install-ModZip([string]$zipPath, $paths, [string]$label, [scriptblock]$tick = $null) {
    # Checks the archive before anything is moved, and puts the old files back when
    # the extraction fails half way.
    $probe = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        foreach ($entry in $probe.Entries) {
            if (-not (Test-ZipEntryName $entry.FullName)) { throw ('unexpected entry in the archive: ' + $entry.FullName) }
        }
    } finally { $probe.Dispose() }
    $old = Move-ModsAside $paths $label
    try {
        $count = Expand-ModZip $zipPath $paths $tick
    } catch {
        $broken = Join-Path $paths.Game 'res_mods'
        if (Test-Path -LiteralPath $broken) { Remove-Item -LiteralPath $broken -Recurse -Force }
        if ($old) { Move-Item -LiteralPath $old -Destination $broken }
        throw
    }
    return [pscustomobject]@{ Files = $count; Previous = $old }
}

function Reset-ToFactory($paths, [string]$zipPath) {
    # Settings back to the mod defaults and res_mods back to a clean copy of the mod.
    # The player's profile, statistics and replays in offhangar_user stay untouched.
    $moved = @()
    if (Test-Path -LiteralPath $paths.UserCfg) {
        if (-not (Test-Path -LiteralPath $paths.Backup)) { New-Item -ItemType Directory -Path $paths.Backup -Force | Out-Null }
        $keep = Join-Path $paths.Backup ('config_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.json')
        Move-Item -LiteralPath $paths.UserCfg -Destination $keep
        $moved += $keep
    }
    $installed = $null
    if ($zipPath -and (Test-Path -LiteralPath $zipPath)) {
        $installed = Install-ModZip $zipPath $paths 'before_reset'
        if ($installed.Previous) { $moved += $installed.Previous }
    }
    return [pscustomobject]@{ Moved = $moved; Reinstalled = ($null -ne $installed) }
}

# ---- github -----------------------------------------------------------------------

function Get-LatestRelease([bool]$includeBeta) {
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.ServicePointManager]::SecurityProtocol -bor [System.Net.SecurityProtocolType]::Tls12
    $client = New-Object System.Net.WebClient
    $client.Headers['User-Agent'] = 'OfflineBattlesLauncher'
    $client.Headers['Accept'] = 'application/vnd.github+json'
    $client.Encoding = [System.Text.Encoding]::UTF8
    $releases = $client.DownloadString($RepoApi + '?per_page=20') | ConvertFrom-Json
    foreach ($release in ($releases | Sort-Object { [datetime]$_.published_at } -Descending)) {
        if ($release.draft) { continue }
        if ($release.prerelease -and -not $includeBeta) { continue }
        $asset = $release.assets | Where-Object { $_.name -like '*.zip' } | Select-Object -First 1
        if ($asset) {
            return [pscustomobject]@{
                Tag = [string]$release.tag_name; Name = [string]$release.name; Published = [datetime]$release.published_at
                AssetId = [string]$asset.id; AssetName = [string]$asset.name; Size = [long]$asset.size
                Url = [string]$asset.browser_download_url; Digest = [string](Get-Prop $asset 'digest' '')
            }
        }
    }
    return $null
}

function Test-Download([string]$file, $release) {
    # '' when the download is intact, else the reason. GitHub publishes a sha256
    # digest for newer uploads; older ones can only be checked by size.
    if (-not (Test-Path -LiteralPath $file)) { return 'file missing' }
    if ((Get-Item -LiteralPath $file).Length -ne $release.Size) { return 'size differs' }
    if ($release.Digest -like 'sha256:*') {
        if ((Get-FileSha256 $file) -ne $release.Digest.Substring(7).ToLowerInvariant()) { return 'checksum differs' }
    }
    return ''
}

function Test-GameRunning($paths) {
    foreach ($proc in @(Get-Process -Name 'WorldOfTanks' -ErrorAction SilentlyContinue)) {
        $file = $null
        try { $file = $proc.MainModule.FileName } catch { $file = $null }
        # an unreadable path (other user / elevated) counts as running: better ask than overwrite
        if (-not $file -or $file.StartsWith($paths.Game.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

# ---- self test --------------------------------------------------------------------

function Invoke-SelfTest {
    function Assert([bool]$condition, [string]$what) {
        if (-not $condition) { throw ('SELFTEST FAILED: ' + $what) }
        Write-Host ('ok   ' + $what)
    }
    $root = Join-Path ([System.IO.Path]::GetTempPath()) ('offh_launcher_test_' + [guid]::NewGuid().ToString('N'))
    $game = Join-Path $root 'game'
    try {
        $mod = Join-Path $game 'res_mods\0.8.2\scripts\client\gui\mods\offhangar'
        New-Item -ItemType Directory -Path (Join-Path $mod 'presets') -Force | Out-Null
        New-Item -ItemType Directory -Path (Join-Path $game 'res\packages') -Force | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $game 'WorldOfTanks.exe'), 'exe')
        [System.IO.File]::WriteAllText((Join-Path $game 'res\packages\a.pkg'), 'package data')
        [System.IO.File]::WriteAllText((Join-Path $mod 'offline_battle.py'), 'print 1')
        [System.IO.File]::WriteAllText((Join-Path $mod 'presets\demo.json'), '{"title": {"en": "Demo", "ru": "\u0414\u0435\u043c\u043e"}, "enemies": ["ussr:MS-1"]}', $Utf8NoBom)
        $p = Get-Paths $game

        # config: launcher keys are written, foreign keys and nested values survive
        New-Item -ItemType Directory -Path $p.UserDir -Force | Out-Null
        [System.IO.File]::WriteAllText($p.UserCfg, '{"nickname": "Vasya", "sway_tuning": {"modern": {"drive": 0.28}}, "team_size_enemies": 3}', $Utf8NoBom)
        Save-UserConfig $p @{ team_size_enemies = 10; bot_difficulty_enemies = 'easy'; economy_xp_factor = [double]2; bot_clan_tags = $true }
        $cfg = Read-UserConfig $p
        Assert ($cfg.nickname -eq 'Vasya' -and $cfg.sway_tuning.modern.drive -eq 0.28) 'config keeps foreign keys'
        Assert ($cfg.team_size_enemies -eq 10 -and $cfg.bot_difficulty_enemies -eq 'easy' -and $cfg.economy_xp_factor -eq 2 -and $cfg.bot_clan_tags -eq $true) 'config writes launcher keys'
        [System.IO.File]::WriteAllText($p.UserCfg, 'not json at all')
        Save-UserConfig $p @{ battle_preset = 'demo' }
        Assert ((Read-UserConfig $p).battle_preset -eq 'demo') 'broken config is replaced by a valid one'

        # presets
        $presets = Get-Presets $p 'ru'
        Assert ($presets.Count -eq 1 -and $presets[0].Id -eq 'demo' -and $presets[0].Title -eq ([string][char]0x414 + [char]0x435 + [char]0x43C + [char]0x43E)) 'presets are listed with localized titles'

        # drop-down lists: a saved number selects its entry
        $factors = @((New-Item2 'half' 0.5), (New-Item2 'normal' 1.0), (New-Item2 'double' 2.0))
        Assert ((Find-Index $factors ([double]1)) -eq 1 -and (Find-Index $factors ('2.0' | ConvertFrom-Json)) -eq 2 -and (Find-Index $factors ([double]0.5)) -eq 0) 'saved factors select their entry'

        # backup, verify, repair
        $count = Save-ModBackup $p
        Assert ($count -eq 4) 'backup hashes every tracked file'
        $manifest = Read-JsonFile $p.Manifest
        Assert ((Compare-Manifest $p $manifest).Count -eq 0) 'fresh backup verifies clean'
        [System.IO.File]::WriteAllText((Join-Path $mod 'offline_battle.py'), 'print 2')
        Remove-Item -LiteralPath (Join-Path $mod 'presets\demo.json')
        [System.IO.File]::WriteAllText((Join-Path $game 'res\packages\a.pkg'), 'package dat4')
        $problems = Compare-Manifest $p $manifest
        Assert ($problems.Count -eq 3) 'verify finds changed, missing and bit-flipped files'
        $result = Restore-FromBackup $p $problems
        Assert ($result.Restored.Count -eq 2 -and $result.Lost.Count -eq 1 -and $result.Lost[0] -eq 'res\packages\a.pkg') 'repair restores mod files, reports game data'
        Assert ([System.IO.File]::ReadAllText((Join-Path $mod 'offline_battle.py')) -eq 'print 1') 'repaired file has the old content'

        # release zip: safe names only
        Assert (Test-ZipEntryName 'res_mods/0.8.2/scripts/client/x.py') 'zip: mod path accepted'
        Assert (Test-ZipEntryName 'Offline_Launcher.bat') 'zip: launcher accepted'
        foreach ($bad in @('../evil.txt', 'res_mods/../../evil', '/abs/path', 'C:/Windows/x', 'WorldOfTanks.exe', 'res/packages/a.pkg', '')) {
            Assert (-not (Test-ZipEntryName $bad)) ('zip: refused ' + $bad)
        }
        $stage = Join-Path $root 'stage'
        New-Item -ItemType Directory -Path (Join-Path $stage 'res_mods\0.8.2\scripts\client\gui\mods\offhangar') -Force | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $stage 'res_mods\0.8.2\scripts\client\gui\mods\offhangar\offline_battle.py'), 'print 3')
        $goodZip = Join-Path $root 'good.zip'
        [System.IO.Compression.ZipFile]::CreateFromDirectory($stage, $goodZip)
        [System.IO.File]::WriteAllText((Join-Path $game 'res_mods\0.8.2\foreign_mod.txt'), 'xvm')
        $install = Install-ModZip $goodZip $p 'before_update'
        Assert ($install.Files -eq 1 -and [System.IO.File]::ReadAllText((Join-Path $mod 'offline_battle.py')) -eq 'print 3') 'update installs the new files'
        Assert (-not (Test-Path -LiteralPath (Join-Path $game 'res_mods\0.8.2\foreign_mod.txt')) -and (Test-Path -LiteralPath (Join-Path $install.Previous '0.8.2\foreign_mod.txt'))) 'update moves the old res_mods into the backup'

        $evilZip = Join-Path $root 'evil.zip'
        $archive = [System.IO.Compression.ZipFile]::Open($evilZip, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $entry = $archive.CreateEntry('res_mods/0.8.2/scripts/client/gui/mods/offhangar/offline_battle.py')
            $writer = New-Object System.IO.StreamWriter($entry.Open()); $writer.Write('print 4'); $writer.Dispose()
            $entry = $archive.CreateEntry('../escaped.txt')
            $writer = New-Object System.IO.StreamWriter($entry.Open()); $writer.Write('x'); $writer.Dispose()
        } finally { $archive.Dispose() }
        $refused = $false
        try { Install-ModZip $evilZip $p 'x' | Out-Null } catch { $refused = $true }
        Assert ($refused -and -not (Test-Path -LiteralPath (Join-Path $root 'escaped.txt'))) 'zip with a path outside the game is refused'
        Assert ([System.IO.File]::ReadAllText((Join-Path $mod 'offline_battle.py')) -eq 'print 3') 'refused zip leaves the installed mod alone'

        $noModZip = Join-Path $root 'nomod.zip'
        $archive = [System.IO.Compression.ZipFile]::Open($noModZip, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $entry = $archive.CreateEntry('res_mods/readme.txt')
            $writer = New-Object System.IO.StreamWriter($entry.Open()); $writer.Write('x'); $writer.Dispose()
        } finally { $archive.Dispose() }
        $refused = $false
        try { Install-ModZip $noModZip $p 'x' | Out-Null } catch { $refused = $true }
        Assert ($refused -and [System.IO.File]::ReadAllText((Join-Path $mod 'offline_battle.py')) -eq 'print 3') 'zip without the mod is refused and the old mod is put back'

        # download check
        $release = [pscustomobject]@{ Size = (Get-Item -LiteralPath $goodZip).Length; Digest = ('sha256:' + (Get-FileSha256 $goodZip)) }
        Assert ((Test-Download $goodZip $release) -eq '') 'download check accepts the right file'
        $release.Digest = 'sha256:' + ('0' * 64)
        Assert ((Test-Download $goodZip $release) -eq 'checksum differs') 'download check catches a wrong checksum'
        $release.Size = 1
        Assert ((Test-Download $goodZip $release) -eq 'size differs') 'download check catches a wrong size'

        # factory reset
        [System.IO.File]::WriteAllText((Join-Path $p.UserDir 'offhangar_state.dat'), 'profile')
        Save-UserConfig $p @{ battle_preset = 'demo' }
        [System.IO.File]::WriteAllText((Join-Path $game 'res_mods\0.8.2\other_mod.txt'), 'other')
        $reset = Reset-ToFactory $p $goodZip
        Assert ($reset.Reinstalled -and -not (Test-Path -LiteralPath $p.UserCfg)) 'reset removes the settings file'
        Assert ([System.IO.File]::ReadAllText((Join-Path $p.UserDir 'offhangar_state.dat')) -eq 'profile') 'reset keeps the player profile'
        Assert (-not (Test-Path -LiteralPath (Join-Path $game 'res_mods\0.8.2\other_mod.txt')) -and $reset.Moved.Count -eq 2) 'reset moves other mods and the old config into the backup'
        Assert (-not (Test-GameRunning $p)) 'no game is running from the test folder'
        Write-Host 'SELFTEST PASSED'
    } finally {
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
    }
}

if ($SelfTest) { Invoke-SelfTest; exit 0 }

# ---- window -----------------------------------------------------------------------

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$P = Get-Paths $GameDir
$langAll = Read-JsonFile (Join-Path $PSScriptRoot 'launcher_lang.json')
$cfg = Read-UserConfig $P
$Lang = [string](Get-Prop $cfg 'language_override' '')
if (-not (Get-Prop $langAll $Lang $null)) { $Lang = [System.Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName }
if (-not (Get-Prop $langAll $Lang $null)) { $Lang = 'en' }
function T([string]$key) {
    # missing translation -> English -> the key itself
    return [string](Get-Prop (Get-Prop $langAll $Lang $null) $key (Get-Prop (Get-Prop $langAll 'en' $null) $key $key))
}

if (-not (Test-Path -LiteralPath $P.Exe)) {
    [void][System.Windows.Forms.MessageBox]::Show((T 'no_game') + "`n`n" + $P.Game, (T 'title'), 'OK', 'Error')
    exit 1
}

$form = New-Object System.Windows.Forms.Form
$form.Text = T 'title'
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.ClientSize = New-Object System.Drawing.Size(560, 640)
$form.Font = New-Object System.Drawing.Font('Segoe UI', 9.5)

$script:Y = 12
function Add-Row([string]$labelKey, [object[]]$items, [int]$selected) {
    # one labelled drop-down per row; items are {Text, Value} pairs
    $label = New-Object System.Windows.Forms.Label
    $label.Text = T $labelKey
    $label.Location = New-Object System.Drawing.Point(16, ($script:Y + 4))
    $label.Size = New-Object System.Drawing.Size(210, 22)
    $combo = New-Object System.Windows.Forms.ComboBox
    $combo.DropDownStyle = 'DropDownList'
    $combo.Location = New-Object System.Drawing.Point(230, $script:Y)
    $combo.Size = New-Object System.Drawing.Size(312, 26)
    $combo.DisplayMember = 'Text'
    foreach ($item in $items) { [void]$combo.Items.Add($item) }
    if ($combo.Items.Count -gt 0) { $combo.SelectedIndex = [Math]::Max(0, [Math]::Min($selected, $combo.Items.Count - 1)) }
    $form.Controls.Add($label)
    $form.Controls.Add($combo)
    $script:Y += 30
    return $combo
}
function Add-Header([string]$key) {
    $label = New-Object System.Windows.Forms.Label
    $label.Text = T $key
    $label.Font = New-Object System.Drawing.Font('Segoe UI', 9.5, [System.Drawing.FontStyle]::Bold)
    $label.Location = New-Object System.Drawing.Point(12, ($script:Y + 4))
    $label.Size = New-Object System.Drawing.Size(530, 22)
    $form.Controls.Add($label)
    $script:Y += 28
}

$presets = Get-Presets $P $Lang

Add-Header 'h_battle'
$presetItems = @(New-Item2 (T 'preset_none') '') + @($presets | ForEach-Object { New-Item2 $_.Title $_.Id })
$cbPreset = Add-Row 'preset' $presetItems (Find-Index $presetItems (Get-Prop $cfg 'battle_preset' ''))
$mapItems = @(New-Item2 (T 'map_random') '') + @($Maps.Keys | ForEach-Object { New-Item2 $Maps[$_] $_ })
$cbMap = Add-Row 'map' $mapItems (Find-Index $mapItems (Get-Prop $cfg 'force_map' ''))
$modeItems = @((New-Item2 (T 'mode_any') ''), (New-Item2 (T 'mode_ctf') 'ctf'), (New-Item2 (T 'mode_domination') 'domination'), (New-Item2 (T 'mode_assault') 'assault'))
$cbMode = Add-Row 'mode' $modeItems (Find-Index $modeItems (Get-Prop $cfg 'force_gameplay' ''))
$sizeItems = @(New-Item2 (T 'size_hangar') 0) + @(1..15 | ForEach-Object { New-Item2 ([string]$_) $_ })
$cbAllies = Add-Row 'size_allies' $sizeItems (Find-Index $sizeItems (Get-Prop $cfg 'team_size_allies' 0))
$cbEnemies = Add-Row 'size_enemies' $sizeItems (Find-Index $sizeItems (Get-Prop $cfg 'team_size_enemies' 0))

Add-Header 'h_bots'
$tierItems = @((New-Item2 (T 'tier_easy') 'easy'), (New-Item2 (T 'tier_medium') 'medium'), (New-Item2 (T 'tier_hard') 'hard'), (New-Item2 (T 'tier_mixed') 'mixed'))
$cbTierAllies = Add-Row 'tier_allies' $tierItems (Find-Index $tierItems (Get-Prop $cfg 'bot_difficulty_allies' 'hard'))
$cbTierEnemies = Add-Row 'tier_enemies' $tierItems (Find-Index $tierItems (Get-Prop $cfg 'bot_difficulty_enemies' 'hard'))

Add-Header 'h_economy'
$factorItems = @((New-Item2 (T 'factor_05') 0.5), (New-Item2 (T 'factor_1') 1.0), (New-Item2 (T 'factor_2') 2.0), (New-Item2 (T 'factor_5') 5.0))
$cbXp = Add-Row 'xp' $factorItems (Find-Index $factorItems ([double](Get-Prop $cfg 'economy_xp_factor' 1.0)))
$cbCredits = Add-Row 'credits' $factorItems (Find-Index $factorItems ([double](Get-Prop $cfg 'economy_credits_factor' 1.0)))

Add-Header 'h_other'
$langItems = @((New-Item2 (T 'language_auto') ''), (New-Item2 'English' 'en'), (New-Item2 'Deutsch' 'de'), (New-Item2 ([string]::new([char[]](0x420, 0x443, 0x441, 0x441, 0x43A, 0x438, 0x439))) 'ru'))
$cbLang = Add-Row 'language' $langItems (Find-Index $langItems (Get-Prop $cfg 'language_override' ''))
$countItems = @(5, 10, 20, 30 | ForEach-Object { New-Item2 ((T 'seconds') -f $_) ([double]$_) })
$cbCountdown = Add-Row 'countdown' $countItems (Find-Index $countItems ([double](Get-Prop $cfg 'prebattle_countdown_seconds' 20.0)))

function Add-Check([string]$key, [bool]$checked) {
    $box = New-Object System.Windows.Forms.CheckBox
    $box.Text = T $key
    $box.Checked = $checked
    $box.Location = New-Object System.Drawing.Point(18, $script:Y)
    $box.Size = New-Object System.Drawing.Size(524, 24)
    $form.Controls.Add($box)
    $script:Y += 26
    return $box
}
$chkClans = Add-Check 'clan_tags' ([bool](Get-Prop $cfg 'bot_clan_tags' $false))
$chkTrainer = Add-Check 'trainer' ([bool](Get-Prop $cfg 'trainer_mode' $false))
$chkBeta = Add-Check 'beta' $false

$info = New-Object System.Windows.Forms.Label
$info.Location = New-Object System.Drawing.Point(16, ($script:Y + 2))
$info.Size = New-Object System.Drawing.Size(528, 70)
$info.ForeColor = [System.Drawing.Color]::DimGray
$form.Controls.Add($info)
$script:Y += 76

$progress = New-Object System.Windows.Forms.ProgressBar
$progress.Location = New-Object System.Drawing.Point(16, $script:Y)
$progress.Size = New-Object System.Drawing.Size(528, 14)
$form.Controls.Add($progress)
$script:Y += 22

function New-Button([string]$key, [int]$x, [int]$y, [int]$width) {
    $button = New-Object System.Windows.Forms.Button
    $button.Text = T $key
    $button.Location = New-Object System.Drawing.Point($x, $y)
    $button.Size = New-Object System.Drawing.Size($width, 32)
    $form.Controls.Add($button)
    return $button
}
$btnPlay = New-Button 'play' 16 $script:Y 260
$btnSave = New-Button 'save' 284 $script:Y 260
$script:Y += 40
$btnUpdate = New-Button 'update' 16 $script:Y 260
$btnReset = New-Button 'reset' 284 $script:Y 260
$script:Y += 36
$btnBackup = New-Button 'backup' 16 $script:Y 260
$btnVerify = New-Button 'verify' 284 $script:Y 260
$script:Y += 44
$form.ClientSize = New-Object System.Drawing.Size(560, $script:Y)

function Set-Info([string]$text) { $info.Text = $text; [System.Windows.Forms.Application]::DoEvents() }
function Show-Error([string]$text) { [void][System.Windows.Forms.MessageBox]::Show($text, (T 'title'), 'OK', 'Error') }
function Confirm-Action([string]$text) { return ([System.Windows.Forms.MessageBox]::Show($text, (T 'title'), 'YesNo', 'Warning') -eq 'Yes') }

function Update-PresetState {
    # a scenario brings its own map, mode and line-ups
    $free = ($cbPreset.SelectedItem.Value -eq '')
    foreach ($combo in @($cbMap, $cbMode, $cbAllies, $cbEnemies)) { $combo.Enabled = $free }
    if ($free) { $info.Text = T 'hint' }
    else { $info.Text = ($presets | Where-Object { $_.Id -eq $cbPreset.SelectedItem.Value } | Select-Object -First 1).Description }
}
$cbPreset.Add_SelectedIndexChanged({ Update-PresetState })
$cbLang.Add_SelectedIndexChanged({ $info.Text = T 'language_hint' })
Update-PresetState

function Save-Options {
    Save-UserConfig $P @{
        language_override = [string]$cbLang.SelectedItem.Value
        battle_preset = [string]$cbPreset.SelectedItem.Value
        force_map = [string]$cbMap.SelectedItem.Value
        force_gameplay = [string]$cbMode.SelectedItem.Value
        team_size_allies = [int]$cbAllies.SelectedItem.Value
        team_size_enemies = [int]$cbEnemies.SelectedItem.Value
        bot_difficulty_allies = [string]$cbTierAllies.SelectedItem.Value
        bot_difficulty_enemies = [string]$cbTierEnemies.SelectedItem.Value
        economy_xp_factor = [double]$cbXp.SelectedItem.Value
        economy_credits_factor = [double]$cbCredits.SelectedItem.Value
        prebattle_countdown_seconds = [double]$cbCountdown.SelectedItem.Value
        bot_clan_tags = [bool]$chkClans.Checked
        trainer_mode = [bool]$chkTrainer.Checked
    }
}

# progress over a known number of bytes; DoEvents keeps the window alive while hashing
$script:Done = [long]0
$script:Total = [long]1
function Start-Progress([long]$total) { $script:Done = 0; $script:Total = [Math]::Max([long]1, $total); $progress.Value = 0 }
$Tick = {
    param($bytes)
    $script:Done += [long]$bytes
    $progress.Value = [int][Math]::Min(100, 100 * $script:Done / $script:Total)
    [System.Windows.Forms.Application]::DoEvents()
}
function Invoke-Busy([scriptblock]$work) {
    # one long job at a time; errors end up in a message box, never in a dead window
    foreach ($button in @($btnPlay, $btnSave, $btnUpdate, $btnBackup, $btnVerify, $btnReset)) { $button.Enabled = $false }
    try { & $work } catch { Show-Error ([string]$_.Exception.Message) } finally {
        foreach ($button in @($btnPlay, $btnSave, $btnUpdate, $btnBackup, $btnVerify, $btnReset)) { $button.Enabled = $true }
        $progress.Value = 0
    }
}
function Get-TrackedBytes { return [long]((Get-TrackedFiles $P | Measure-Object Length -Sum).Sum) }

function Get-ReleaseZip([bool]$download) {
    # the release the launcher installed last, or a fresh download
    $state = Read-JsonFile $P.State
    $cached = [string](Get-Prop $state 'zip' '')
    if (-not $download -and $cached -and (Test-Path -LiteralPath $cached)) { return $cached }
    if (-not $download) { return '' }
    Set-Info (T 'checking')
    $release = Get-LatestRelease $chkBeta.Checked
    if (-not $release) { throw (T 'no_release') }
    if ((Get-Prop $state 'asset' '') -eq $release.AssetId -and $cached -and (Test-Path -LiteralPath $cached)) {
        Set-Info ((T 'up_to_date') -f $release.Name)
        return ''
    }
    # The API answer is outside data: only this repository's own release files are fetched,
    # and the local file name is built from the numeric asset id, not from the asset name.
    if ($release.Url -notlike 'https://github.com/fr3asikx/WoT-0.8.2-offline-Battles/releases/download/*' -or $release.AssetId -notmatch '^\d+$') {
        throw (T 'no_release')
    }
    if (-not (Confirm-Action ((T 'ask_update') -f $release.Name, $release.Published.ToString('d'), [Math]::Round($release.Size / 1MB)))) { return '' }
    if (-not (Test-Path -LiteralPath $P.Downloads)) { New-Item -ItemType Directory -Path $P.Downloads -Force | Out-Null }
    $target = Join-Path $P.Downloads ('release_' + $release.AssetId + '.zip')
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force }
    $client = New-Object System.Net.WebClient
    $client.Headers['User-Agent'] = 'OfflineBattlesLauncher'
    $task = $client.DownloadFileTaskAsync([uri]$release.Url, $target)
    Start-Progress $release.Size
    while (-not $task.IsCompleted) {
        # polled instead of event-driven: the window stays alive and no handler is needed
        Start-Sleep -Milliseconds 200
        if (Test-Path -LiteralPath $target) { $script:Done = (Get-Item -LiteralPath $target).Length; & $Tick 0 }
        Set-Info ((T 'downloading') -f [Math]::Round($script:Done / 1MB), [Math]::Round($release.Size / 1MB))
    }
    $client.Dispose()
    if ($task.IsFaulted) { throw ((T 'bad_download') -f $task.Exception.InnerException.Message) }
    $problem = Test-Download $target $release
    if ($problem) { throw ((T 'bad_download') -f $problem) }
    # remembered only once the files are really installed (Save-InstalledState)
    $script:Downloaded = [pscustomobject]@{ asset = $release.AssetId; tag = $release.Tag; name = $release.Name; zip = $target }
    return $target
}

$script:Downloaded = $null
function Save-InstalledState {
    if ($script:Downloaded) { Write-JsonFile $P.State $script:Downloaded; $script:Downloaded = $null }
}

$btnSave.Add_Click({ Invoke-Busy { Save-Options; Set-Info (T 'saved') } })

$btnPlay.Add_Click({
    Invoke-Busy {
        Save-Options
        Start-Process -FilePath $P.Exe -WorkingDirectory $P.Game
        $form.Close()
    }
})

$btnUpdate.Add_Click({
    Invoke-Busy {
        if (Test-GameRunning $P) { throw (T 'game_running') }
        $zip = Get-ReleaseZip $true
        if (-not $zip) { return }
        Set-Info (T 'installing')
        Start-Progress (Get-Item -LiteralPath $zip).Length
        $result = Install-ModZip $zip $P 'before_update'
        Save-InstalledState
        Set-Info ((T 'installed') -f $result.Files, $P.Backup)
    }
})

$btnBackup.Add_Click({
    Invoke-Busy {
        Set-Info (T 'backing_up')
        Start-Progress (Get-TrackedBytes)
        $count = Save-ModBackup $P $Tick
        Set-Info ((T 'backed_up') -f $count)
    }
})

$btnVerify.Add_Click({
    Invoke-Busy {
        $manifest = Read-JsonFile $P.Manifest
        if (-not $manifest) { throw (T 'no_backup') }
        Set-Info (T 'verifying')
        Start-Progress (Get-TrackedBytes)
        $problems = Compare-Manifest $P $manifest $Tick
        if ($problems.Count -eq 0) { Set-Info (T 'verify_ok'); return }
        $names = ($problems | Select-Object -First 12 | ForEach-Object { $_.Path }) -join "`n"
        if (-not (Confirm-Action ((T 'ask_repair') -f $problems.Count, $names))) { Set-Info ((T 'verify_bad') -f $problems.Count); return }
        if (Test-GameRunning $P) { throw (T 'game_running') }
        $result = Restore-FromBackup $P $problems
        $text = (T 'repaired') -f $result.Restored.Count
        if ($result.Lost.Count -gt 0) { $text += ' ' + ((T 'not_repaired') -f $result.Lost.Count, (($result.Lost | Select-Object -First 6) -join ', ')) }
        Set-Info $text
    }
})

$btnReset.Add_Click({
    Invoke-Busy {
        if (Test-GameRunning $P) { throw (T 'game_running') }
        if (-not (Confirm-Action ((T 'ask_reset') -f $P.Backup))) { return }
        $zip = Get-ReleaseZip $false
        # no downloaded release yet: try to get one; offline, only the settings are reset
        if (-not $zip) { try { $zip = Get-ReleaseZip $true } catch { $zip = '' } }
        $result = Reset-ToFactory $P $zip
        if ($result.Reinstalled) { Save-InstalledState; Set-Info ((T 'reset_done') -f $P.Backup) }
        else { Set-Info ((T 'reset_config_only') -f $P.Backup) }
    }
})

if ($RenderTo) {
    # the window is never shown here, so the handles have to be created by hand
    [void]$form.Handle
    foreach ($control in $form.Controls) { [void]$control.Handle }
    $picture = New-Object System.Drawing.Bitmap($form.Width, $form.Height)
    $form.DrawToBitmap($picture, (New-Object System.Drawing.Rectangle(0, 0, $form.Width, $form.Height)))
    $picture.Save($RenderTo, [System.Drawing.Imaging.ImageFormat]::Png)
    exit 0
}
[void]$form.ShowDialog()
