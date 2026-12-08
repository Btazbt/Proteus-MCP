# Capture a screen rectangle and OCR it with Windows.Media.Ocr. Prints the recognized text.
# -Out is always the native-size capture. -Preprocess binarizes, pads, and upscales 4x in a temp file for OCR only.
param([int]$L, [int]$T, [int]$R, [int]$B, [string]$Out, [switch]$Preprocess, [int]$Scale = 4)
Add-Type -AssemblyName System.Drawing
$w = $R - $L; $h = $B - $T
if ($w -lt 1 -or $h -lt 1) { exit 2 }
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($L, $T, 0, 0, (New-Object System.Drawing.Size $w, $h))
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose()

function New-OcrBitmap($source, $scale) {
    $sw = $source.Width; $sh = $source.Height
    $sum = [int64]0
    $lums = New-Object 'int[]' ($sw * $sh)
    for ($y = 0; $y -lt $sh; $y++) {
        for ($x = 0; $x -lt $sw; $x++) {
            $c = $source.GetPixel($x, $y)
            $lum = [int](0.299 * $c.R + 0.587 * $c.G + 0.114 * $c.B)
            $lums[$y * $sw + $x] = $lum
            $sum += $lum
        }
    }
    $mean = $sum / [Math]::Max($sw * $sh, 1)
    $pad = 16
    $bw = $sw + (2 * $pad); $bh = $sh + (2 * $pad)
    $binary = New-Object System.Drawing.Bitmap $bw, $bh
    $bg = [System.Drawing.Graphics]::FromImage($binary)
    $bg.Clear([System.Drawing.Color]::White)
    for ($y = 0; $y -lt $sh; $y++) {
        for ($x = 0; $x -lt $sw; $x++) {
            $ink = $lums[$y * $sw + $x]
            if ($mean -lt 140) { $ink = 255 - $ink }
            $v = $(if ($ink -lt 160) { 0 } else { 255 })
            $binary.SetPixel($x + $pad, $y + $pad, [System.Drawing.Color]::FromArgb($v, $v, $v))
        }
    }
    $bg.Dispose()
    if ($scale -lt 1) { $scale = 1 }
    $big = New-Object System.Drawing.Bitmap ($bw * $scale), ($bh * $scale)
    $g2 = [System.Drawing.Graphics]::FromImage($big)
    $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::NearestNeighbor
    $g2.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::Half
    $g2.DrawImage($binary, 0, 0, $bw * $scale, $bh * $scale)
    $g2.Dispose(); $binary.Dispose()
    return $big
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
