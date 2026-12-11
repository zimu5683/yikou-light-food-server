package com.yikou.lightfood

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WpsRuntimeInternalsTest {

    @Test
    fun buildCommand_containsProotBindsAndParamsFile() {
        val command = WpsRuntimeInternals.buildCommand(
            prootPath = "/data/app/lib/arm64/libproot.so",
            kdocsPath = "/data/app/lib/arm64/libkdocs_cli.so",
            shimPath = "/data/app/lib/arm64/libxdgopen_shim.so",
            resolvConfPath = "/data/user/0/app/files/wps/resolv.conf",
            args = listOf("sheet", "get-range-data"),
            paramsFile = "/data/user/0/app/files/wps/tmp/x.json",
        )

        assertEquals("/data/app/lib/arm64/libproot.so", command[0])
        assertEquals("-b", command[1])
        assertTrue(command[2].endsWith("resolv.conf:/etc/resolv.conf"))
        assertEquals("-b", command[3])
        assertTrue(command[4].endsWith("libxdgopen_shim.so:/usr/bin/xdg-open"))
        assertEquals("/data/app/lib/arm64/libkdocs_cli.so", command[5])
        assertEquals(listOf("sheet", "get-range-data"), command.subList(6, 8))
        assertEquals(listOf("--file", "/data/user/0/app/files/wps/tmp/x.json"),
            command.subList(8, 10))
    }

    @Test
    fun buildCommand_omitsFileWhenNoParams() {
        val command = WpsRuntimeInternals.buildCommand(
            prootPath = "proot",
            kdocsPath = "kdocs",
            shimPath = "shim",
            resolvConfPath = "resolv",
            args = listOf("auth", "status"),
        )
        assertEquals(listOf("auth", "status"), command.takeLast(2))
        assertFalse(command.contains("--file"))
    }

    @Test
    fun composeResolvConf_writesNameserversAndOptions() {
        val text = WpsRuntimeInternals.composeResolvConf(
            listOf("8.8.8.8", "8.8.8.8", "", "2001:4860:4860::8888")
        )
        assertEquals(
            "nameserver 8.8.8.8\nnameserver 2001:4860:4860::8888\n" +
                "options timeout:2 attempts:2\n",
            text,
        )
    }

    @Test
    fun normalizeDnsServers_filtersScopedAndLinkLocalAndFallsBack() {
        val normalized = WpsRuntimeInternals.normalizeDnsServers(
            listOf("8.8.8.8", "2001:db8::1", "fe80::1%wlan0", "fe80::2", "", "1.1.1.1")
        )
        assertEquals(listOf("8.8.8.8", "2001:db8::1", "1.1.1.1"), normalized)

        assertEquals(WpsRuntimeInternals.DEFAULT_DNS,
            WpsRuntimeInternals.normalizeDnsServers(listOf("fe80::1")))
    }

    @Test
    fun classifyCliFailure_mapsKnownCodes() {
        assertEquals("TIMEOUT",
            WpsRuntimeInternals.classifyCliFailure(-1, "", "", timedOut = true))
        assertEquals("SECCOMP_BLOCKED",
            WpsRuntimeInternals.classifyCliFailure(159, "", "SIGSYS: bad system call", false))
        assertEquals("TLS_CA_FAILED",
            WpsRuntimeInternals.classifyCliFailure(1, "",
                "x509: certificate signed by unknown authority", false))
        assertEquals("DNS_FAILED",
            WpsRuntimeInternals.classifyCliFailure(1, "",
                "lookup mcp-center.wps.cn: connection refused", false))
        assertEquals("RUNTIME_CRASHED",
            WpsRuntimeInternals.classifyCliFailure(2, "", "boom", false))
        assertNull(WpsRuntimeInternals.classifyCliFailure(0, "{}", "", false))
    }

    @Test
    fun filesDirFallback_onlyEnabledForOldTargetSdk() {
        assertTrue(WpsRuntimeInternals.shouldUseFilesDirFallback(28))
        assertFalse(WpsRuntimeInternals.shouldUseFilesDirFallback(29))
        assertFalse(WpsRuntimeInternals.shouldUseFilesDirFallback(35))
    }

    @Test
    fun runtimeBinaryNames_matchFetchScriptOutput() {
        assertEquals(
            listOf("libproot.so", "libproot_loader.so", "libtalloc.so",
                "libandroid-shmem.so", "libkdocs_cli.so", "libxdgopen_shim.so"),
            WpsRuntimeInternals.RUNTIME_BINARY_NAMES,
        )
    }

    @Test
    fun runtimePath_putsBindShimDirectoryFirst() {
        val entries = WpsRuntimeInternals.RUNTIME_PATH.split(":")
        assertEquals("/usr/bin", entries.first())
        assertTrue(entries.contains("/system/bin"))
    }

    @Test
    fun isSupportedAuthUrl_rejectsNonHttpSchemes() {
        assertTrue(WpsRuntimeInternals.isSupportedAuthUrl("https://example.invalid/auth"))
        assertTrue(WpsRuntimeInternals.isSupportedAuthUrl("http://127.0.0.1/cb"))
        assertFalse(WpsRuntimeInternals.isSupportedAuthUrl("file:///etc/passwd"))
        assertFalse(WpsRuntimeInternals.isSupportedAuthUrl("javascript:alert(1)"))
        assertFalse(WpsRuntimeInternals.isSupportedAuthUrl(""))
    }

    // ------------------------------------------------------------------
    // 批量执行（一次 proot 进程跑一批命令）
    // ------------------------------------------------------------------
    private val batchDir = "/data/user/0/app/files/wps/tmp/batch-abc"

    private fun batchEntry(
        index: Int,
        args: List<String> = listOf("sheet", "get-range-data"),
        paramsFile: String? = null,
    ): BatchEntry = BatchEntry(
        args = args,
        paramsFile = paramsFile,
        outFile = "$batchDir/out-$index.txt",
        errFile = "$batchDir/err-$index.txt",
    )

    @Test
    fun buildBatchCommand_usesProotBindsAndSystemShell() {
        val command = WpsRuntimeInternals.buildBatchCommand(
            prootPath = "/data/app/lib/arm64/libproot.so",
            shimPath = "/data/app/lib/arm64/libxdgopen_shim.so",
            resolvConfPath = "/data/user/0/app/files/wps/resolv.conf",
            scriptPath = "$batchDir/run.sh",
        )
        assertEquals(
            listOf(
                "/data/app/lib/arm64/libproot.so",
                "-b", "/data/user/0/app/files/wps/resolv.conf:/etc/resolv.conf",
                "-b", "/data/app/lib/arm64/libxdgopen_shim.so:/usr/bin/xdg-open",
                "/system/bin/sh",
                "$batchDir/run.sh",
            ),
            command,
        )
        assertEquals("/system/bin/sh", WpsRuntimeInternals.SYSTEM_SHELL)
    }

    @Test
    fun buildBatchScript_redirectsOutputsAndRecordsMetaPerEntry() {
        val script = WpsRuntimeInternals.buildBatchScript(
            kdocsPath = "/data/app/lib/arm64/libkdocs_cli.so",
            metaFile = "$batchDir/meta.txt",
            entries = listOf(
                batchEntry(0, paramsFile = "$batchDir/params-0.json"),
                batchEntry(1, args = listOf("sheet", "update-range")),
            ),
        )

        assertTrue(script.startsWith("#!/system/bin/sh\n"))
        // 所有命令必须包在一轮循环里，否则 POSIX sh 的 break 在循环外不生效，
        // 失败后仍会继续跑后面的命令（等于自动重放）。
        assertTrue(script.contains("\nfor _yikou_batch in 1; do\n"))
        assertTrue(script.endsWith("done\n"))
        assertTrue(script.indexOf("for _yikou_batch") <
            script.indexOf("'$batchDir/out-0.txt'"))
        assertTrue(script.indexOf("'$batchDir/out-1.txt'") < script.indexOf("done\n"))
        // 每条命令都出现，且 stdout/stderr 各自重定向到独立文件。
        assertEquals(2, Regex("libkdocs_cli\\.so' ").findAll(script).count())
        assertTrue(script.contains("'$batchDir/out-0.txt'"))
        assertTrue(script.contains("'$batchDir/err-0.txt'"))
        assertTrue(script.contains(" > '$batchDir/out-0.txt' 2> '$batchDir/err-0.txt'"))
        assertTrue(script.contains(" > '$batchDir/out-1.txt' 2> '$batchDir/err-1.txt'"))
        // params 只通过 --file 传，且只给带 params 的那一条加。
        assertTrue(script.contains(" --file '$batchDir/params-0.json' >"))
        assertEquals(1, Regex("--file").findAll(script).count())
        // meta 逐条记录 <index>:rc:<code>，rc != 0 立即 break。
        assertTrue(script.contains("printf '%s\\n' \"0:rc:\$rc\" >> '$batchDir/meta.txt'"))
        assertTrue(script.contains("printf '%s\\n' \"1:rc:\$rc\" >> '$batchDir/meta.txt'"))
        assertEquals(2, Regex("if \\[ \"\\\$rc\" -ne 0 \\]; then break; fi")
            .findAll(script).count())
    }

    @Test
    fun buildBatchScript_quotesSpacesAndSingleQuotesSafely() {
        val script = WpsRuntimeInternals.buildBatchScript(
            kdocsPath = "/data/app/lib/arm64/libkdocs_cli.so",
            metaFile = "$batchDir/meta.txt",
            entries = listOf(
                BatchEntry(
                    args = listOf("sheet", "it's a test", "two words"),
                    paramsFile = "$batchDir/params 0's.json",
                    outFile = "$batchDir/out 0'.txt",
                    errFile = "$batchDir/err-0.txt",
                ),
            ),
        )

        // ' → '\'' ，含空格/单引号的参数与路径都不能提前闭合单引号。
        assertTrue(script.contains("'it'\\''s a test'"))
        assertTrue(script.contains("'two words'"))
        assertTrue(script.contains("--file '$batchDir/params 0'\\''s.json'"))
        assertTrue(script.contains("'$batchDir/out 0'\\''.txt'"))
    }

    @Test
    fun shellQuote_wrapsAndEscapes() {
        assertEquals("'/data/a b'", WpsRuntimeInternals.shellQuote("/data/a b"))
        assertEquals("'it'\\''s'", WpsRuntimeInternals.shellQuote("it's"))
        assertEquals("''", WpsRuntimeInternals.shellQuote(""))
        // 反引号 / $ / 分号在单引号里都是普通字符，不需要额外处理。
        assertEquals("'a\$(rm -rf /);`b`'", WpsRuntimeInternals.shellQuote("a\$(rm -rf /);`b`"))
    }

    @Test
    fun buildBatchScript_emptyEntriesHasOnlyShebang() {
        val script = WpsRuntimeInternals.buildBatchScript(
            kdocsPath = "/data/app/lib/arm64/libkdocs_cli.so",
            metaFile = "$batchDir/meta.txt",
            entries = emptyList(),
        )
        assertTrue(script.startsWith("#!/system/bin/sh\n"))
        assertTrue(script.contains("for _yikou_batch in 1; do\n"))
        assertTrue(script.endsWith("done\n"))
        assertFalse(script.contains("rc="))
        assertFalse(script.contains("--file"))
    }
}
