# Capture a screen rectangle, upscale 3x, and OCR it with Windows.Media.Ocr. Prints the recognized text.
param([int]$L, [int]$T, [int]$R, [int]$B, [string]$Out)
Add-Type -AssemblyName System.Drawing
$w = $R - $L; $h = $B - $T
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($L, $T, 0, 0, (New-Object System.Drawing.Size $w, $h))
$big = New-Object System.Drawing.Bitmap ($w * 3), ($h * 3)
$g2 = [System.Drawing.Graphics]::FromImage($big)
$g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$g2.DrawImage($bmp, 0, 0, $w * 3, $h * 3)
# Keep the file the caller asked for at 1x. OCR uses a temporary 3x copy.
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$ocrOut = Join-Path ([System.IO.Path]::GetTempPath()) ("proteus_mcp_ocr_" + [guid]::NewGuid().ToString() + ".png")
$big.Save($ocrOut, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $g2.Dispose(); $bmp.Dispose(); $big.Dispose()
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
