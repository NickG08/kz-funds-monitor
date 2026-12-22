# Downloads the four Alatau City Invest fund pages and puts them on the branch alatau-pages of the
# repository, gzipped, through the GitHub API. Runs on a computer in Kazakhstan, where the site's
# Cloudflare still serves a plain request (it refuses data centres abroad since 08.12.2026).
# The collector (kzfunds/sources/alatau.py) reads the pages from that branch when the site refuses.
#
# Needs a fine-grained GitHub token with access to this repository only, permission Contents: Read and write,
# in the file %LOCALAPPDATA%\kzfunds\github_token.txt (tools/alatau_pages_install.ps1 creates it).
# Windows PowerShell 5.1; nothing to install.

$ErrorActionPreference = "Stop"
$Repo   = "NickG08/kz-funds-monitor"
$Branch = "alatau-pages"
$Funds  = "harmoney", "allem", "allga", "dostar"
$Dir    = Join-Path $env:LOCALAPPDATA "kzfunds"
$Log    = Join-Path $Dir "alatau_pages.log"
New-Item -ItemType Directory -Force $Dir | Out-Null

function Say($t) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $t" | Tee-Object -FilePath $Log -Append }

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Token = (Get-Content (Join-Path $Dir "github_token.txt") -Raw).Trim()
$H = @{ Authorization = "Bearer $Token"; Accept = "application/vnd.github+json"; "User-Agent" = "kzfunds-alatau-pages" }

function Gzip([byte[]]$b) {
    $ms = New-Object IO.MemoryStream
    $gz = New-Object IO.Compression.GZipStream($ms, [IO.Compression.CompressionMode]::Compress)
    $gz.Write($b, 0, $b.Length); $gz.Close()
    return $ms.ToArray()
}

$ok = 0
foreach ($s in $Funds) {
    try {
        $r = Invoke-WebRequest -Uri "https://alataucityinvest.kz/ipif/$s" -UseBasicParsing -TimeoutSec 90
        $html = $r.Content
        if (-not $html.Contains("historicalData")) { throw "no history on the page (a Cloudflare check instead?)" }
        $bytes = [Text.Encoding]::UTF8.GetBytes($html)
        $api = "https://api.github.com/repos/$Repo/contents/$s.html.gz"
        $sha = $null
        try { $sha = (Invoke-RestMethod -Uri "$($api)?ref=$Branch" -Headers $H).sha } catch { }
        $body = @{ message = "Alatau page $s of $(Get-Date -Format 'dd.MM.yyyy')"; branch = $Branch;
                   content = [Convert]::ToBase64String((Gzip $bytes)) }
        if ($sha) { $body.sha = $sha }
        Invoke-RestMethod -Uri $api -Method Put -Headers $H -Body ($body | ConvertTo-Json) -ContentType "application/json" | Out-Null
        Say "$s : ok, $($bytes.Length) bytes"
        $ok++
    } catch {
        Say "$s : ERROR $($_.Exception.Message)"
    }
}
Say "done: $ok of $($Funds.Count)"
if ($ok -lt $Funds.Count) { exit 1 }
