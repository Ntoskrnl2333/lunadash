# Vendor downloader: pulls frontend libs into static/vendor.
# Tries multiple CDNs so it works behind flaky networks.
$ErrorActionPreference = "Continue"
$dest = "C:\Users\35150\source\repos\lunadash\static\vendor"
New-Item -ItemType Directory -Force -Path "$dest\bootstrap\css", "$dest\bootstrap\js", "$dest\icons", "$dest\echarts" | Out-Null

$files = @{
    "bootstrap\css\bootstrap.min.css" = @(
        "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css",
        "https://unpkg.com/bootstrap@5.3.3/dist/css/bootstrap.min.css",
        "https://cdnjs.cloudflare.com/ajax/libs/bootstrap/5.3.3/css/bootstrap.min.css"
    )
    "bootstrap\js\bootstrap.bundle.min.js" = @(
        "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
        "https://unpkg.com/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
        "https://cdnjs.cloudflare.com/ajax/libs/bootstrap/5.3.3/js/bootstrap.bundle.min.js"
    )
    "echarts\echarts.min.js" = @(
        "https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js",
        "https://unpkg.com/echarts@5.5.1/dist/echarts.min.js",
        "https://cdnjs.cloudflare.com/ajax/libs/echarts/5.5.1/echarts.min.js"
    )
    "icons\bootstrap-icons.min.css" = @(
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
        "https://unpkg.com/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
        "https://cdnjs.cloudflare.com/ajax/libs/bootstrap-icons/1.11.3/font/bootstrap-icons.min.css"
    )
    "icons\bootstrap-icons.woff2" = @(
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2",
        "https://unpkg.com/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2"
    )
}

foreach ($rel in $files.Keys) {
    $target = Join-Path $dest $rel
    $ok = $false
    foreach ($url in $files[$rel]) {
        try {
            Write-Output "trying $rel <- $url"
            Invoke-WebRequest -Uri $url -OutFile $target -TimeoutSec 25 -UseBasicParsing
            $ok = $true
            Write-Output "OK $rel"
            break
        } catch {
            Write-Output "fail $url : $($_.Exception.Message)"
        }
    }
    if (-not $ok) { Write-Output "ALL-FAILED $rel" }
}
Write-Output "vendor-done"
