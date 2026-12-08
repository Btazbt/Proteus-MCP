# Capture a screen rectangle and OCR it with Windows.Media.Ocr. Prints the recognized text.
# -Out is always the native-size capture. -Preprocess binarizes, pads, and upscales 4x in a temp file for OCR only.
# -BitsOnly prints a P1 bitmap of the native binarized crop and does not call OCR.
param([int]$L, [int]$T, [int]$R, [int]$B, [string]$Out, [switch]$Preprocess, [switch]$BitsOnly, [int]$Scale = 4)
Add-Type -AssemblyName System.Drawing
$w = $R - $L; $h = $B - $T
if ($w -lt 1 -or $h -lt 1) { exit 2 }
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($L, $T, 0, 0, (New-Object System.Drawing.Size $w, $h))
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose()

function New-OcrBitmap($source, $scale) {
    # Grayscale, upscale with bicubic so digit holes survive, then threshold
    # so the glyphs are black on white. The caller's PNG stays at native size.
    $sw = $source.Width; $sh = $source.Height
    $sum = [int64]0
    $gray = New-Object System.Drawing.Bitmap $sw, $sh
    for ($y = 0; $y -lt $sh; $y++) {
        for ($x = 0; $x -lt $sw; $x++) {
            $c = $source.GetPixel($x, $y)
            $lum = [int](0.299 * $c.R + 0.587 * $c.G + 0.114 * $c.B)
            $gray.SetPixel($x, $y, [System.Drawing.Color]::FromArgb($lum, $lum, $lum))
            $sum += $lum
        }
    }
    $mean = $sum / [Math]::Max($sw * $sh, 1)
    if ($scale -lt 3) { $scale = 4 }
    $bigW = $sw * $scale; $bigH = $sh * $scale
    $scaled = New-Object System.Drawing.Bitmap $bigW, $bigH
    $gs = [System.Drawing.Graphics]::FromImage($scaled)
    $gs.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $gs.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $gs.DrawImage($gray, 0, 0, $bigW, $bigH)
    $gs.Dispose(); $gray.Dispose()
    $pad = 16
    $out = New-Object System.Drawing.Bitmap ($bigW + (2 * $pad)), ($bigH + (2 * $pad))
    $bg = [System.Drawing.Graphics]::FromImage($out)
    $bg.Clear([System.Drawing.Color]::White)
    for ($y = 0; $y -lt $bigH; $y++) {
        for ($x = 0; $x -lt $bigW; $x++) {
            $ink = $scaled.GetPixel($x, $y).R
            if ($mean -lt 140) { $ink = 255 - $ink }
            $v = $(if ($ink -lt 150) { 0 } else { 255 })
            $out.SetPixel($x + $pad, $y + $pad, [System.Drawing.Color]::FromArgb($v, $v, $v))
        }
    }
    $bg.Dispose(); $scaled.Dispose()
    return $out
}

if ($BitsOnly) {
    $sw = $bmp.Width; $sh = $bmp.Height
    $sumAll = [double]0
    $lums = New-Object 'int[]' ($sw * $sh)
    $hist = New-Object 'int[]' 256
    for ($y = 0; $y -lt $sh; $y++) {
        for ($x = 0; $x -lt $sw; $x++) {
            $c = $bmp.GetPixel($x, $y)
            $lum = [int](0.299 * $c.R + 0.587 * $c.G + 0.114 * $c.B)
            if ($lum -lt 0) { $lum = 0 }
            if ($lum -gt 255) { $lum = 255 }
            $lums[$y * $sw + $x] = $lum
            $hist[$lum]++
            $sumAll += $lum
        }
    }
    $bmp.Dispose()
    $total = [Math]::Max($sw * $sh, 1)
    # Otsu threshold, then ink is the side opposite the corner background.
    $sumB = [double]0; $wB = 0; $best = [double]0; $thresh = 128
    for ($t = 0; $t -lt 256; $t++) {
        $wB += $hist[$t]
        if ($wB -eq 0) { continue }
        $wF = $total - $wB
        if ($wF -le 0) { break }
        $sumB += $t * $hist[$t]
        $diff = ($sumB / $wB) - (($sumAll - $sumB) / $wF)
        $between = [double]$wB * $wF * $diff * $diff
        if ($between -gt $best) { $best = $between; $thresh = $t }
    }
    $bgSamples = @(
        $lums[0],
        $lums[$sw - 1],
        $lums[($sh - 1) * $sw],
        $lums[(($sh - 1) * $sw) + ($sw - 1)]
    )
    $bg = ($bgSamples | Measure-Object -Average).Average
    $darkInk = $bg -ge $thresh
    Write-Output "P1"
    Write-Output "$sw $sh"
    for ($y = 0; $y -lt $sh; $y++) {
        $chars = New-Object char[] $sw
        for ($x = 0; $x -lt $sw; $x++) {
            $lum = $lums[$y * $sw + $x]
            $ink = $(if ($darkInk) { $lum -lt $thresh } else { $lum -gt $thresh })
            $chars[$x] = $(if ($ink) { [char]'1' } else { [char]'0' })
        }
        Write-Output (-join $chars)
    }
    exit 0
}
if ($Preprocess) {
    if ($Scale -lt 3) { $Scale = 4 }
    $big = New-OcrBitmap $bmp $Scale
} else {
    $big = New-Object System.Drawing.Bitmap ($w * 3), ($h * 3)
    $g2 = [System.Drawing.Graphics]::FromImage($big)
    $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g2.DrawImage($bmp, 0, 0, $w * 3, $h * 3)
    $g2.Dispose()
}
$bmp.Dispose()
$ocrOut = Join-Path ([System.IO.Path]::GetTempPath()) ("proteus_mcp_ocr_" + [guid]::NewGuid().ToString() + ".png")
$big.Save($ocrOut, [System.Drawing.Imaging.ImageFormat]::Png)
$big.Dispose()
[Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($WinRtTask, $ResultType) { $asTask = $asTaskGeneric.MakeGenericMethod($ResultType); $netTask = $asTask.Invoke($null, @($WinRtTask)); $netTask.Wait(-1) | Out-Null; $netTask.Result }
$f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ocrOut)) ([Windows.Storage.StorageFile])
$s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
$sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$ocr = Await ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
($ocr.Lines | ForEach-Object { $_.Text }) -join ' | '
Remove-Item -LiteralPath $ocrOut -ErrorAction SilentlyContinue
