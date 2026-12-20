param(
    [Parameter(Mandatory = $true)][string]$InputDocx,
    [Parameter(Mandatory = $true)][string]$OutputPdf
)
# 将指定Word只读渲染为独立PDF；不保存原文档，不操作用户已有Word实例。
$ErrorActionPreference = 'Stop'
$renderInput = (Resolve-Path -LiteralPath $InputDocx).Path
$renderOutput = [System.IO.Path]::GetFullPath($OutputPdf)
if ([System.IO.Path]::GetExtension($renderInput) -ine '.docx') { throw '输入必须是DOCX文件' }
if ([System.IO.Path]::GetExtension($renderOutput) -ine '.pdf') { throw '输出必须是PDF文件' }
if (Test-Path -LiteralPath $renderOutput) { throw '目标PDF已存在，请指定新路径，防止覆盖已有验证产物' }
[void][System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($renderOutput))
$renderWord = $null
$renderDocuments = $null
$renderDocument = $null
try {
    # 创建本脚本独享的隐藏实例，禁用宏及提示，只读打开输入文件。
    $renderWord = New-Object -ComObject Word.Application
    $renderWord.Visible = $false
    $renderWord.DisplayAlerts = 0
    $renderWord.AutomationSecurity = 3
    $renderDocuments = $renderWord.Documents
    $renderDocument = $renderDocuments.Open($renderInput, $false, $true, $false)
    $renderDocument.ExportAsFixedFormat($renderOutput, 17)
    if (-not (Test-Path -LiteralPath $renderOutput)) { throw 'Word未生成PDF' }
    Write-Output $renderOutput
}
finally {
    # 清理失败也继续释放剩余COM引用；不查找或终止其他Word进程。
    try {
        if ($null -ne $renderDocument) { $renderDocument.Close(0) }
    }
    finally {
        try {
            if ($null -ne $renderWord) { $renderWord.Quit() }
        }
        finally {
            foreach ($renderComObject in @($renderDocument, $renderDocuments, $renderWord)) {
                if ($null -ne $renderComObject) {
                    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($renderComObject)
                }
            }
        }
    }
}
