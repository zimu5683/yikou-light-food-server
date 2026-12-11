package com.yikou.lightfood

/**
 * 批量执行里的一条 kdocs-cli 命令。
 *
 * ``paramsFile`` 为 null 表示不要 ``--file``；outFile/errFile 是宿主侧绝对路径，
 * 由 sh 直接重定向写入，Python 执行完负责读取并删除。
 */
data class BatchEntry(
    val args: List<String>,
    val paramsFile: String?,
    val outFile: String,
    val errFile: String,
)

/**
 * WpsRuntime 的纯函数部分，刻意不依赖 Android Context/Process，便于 JVM 单测。
 * 真机执行路径在 WpsRuntime.runCommand() 中，只负责把这里的字符串/命令接过去。
 */
object WpsRuntimeInternals {
    /** DNS 完全读不到时的公共解析器兜底（VPN/fake-ip 太复杂时人工可改 resolv 文件）。 */
    val DEFAULT_DNS: List<String> = listOf("223.5.5.5", "119.29.29.29")

    /** APK 内所有运行时组件文件名。 */
    val RUNTIME_BINARY_NAMES: List<String> = listOf(
        "libproot.so",
        "libproot_loader.so",
        "libtalloc.so",
        "libandroid-shmem.so",
        "libkdocs_cli.so",
        "libxdgopen_shim.so",
    )

    /**
     * M0 停机点：targetSdk >= 29 时 Android 的 W^X 会阻止从应用数据目录执行，
     * 因此只有当 APK 显式降级到 targetSdk <= 28 时才复制到 filesDir 执行。
     */
    fun shouldUseFilesDirFallback(targetSdk: Int): Boolean = targetSdk in 1..28

    /**
     * proot 内部 PATH。
     *
     * ``/usr/bin`` 必须排第一：kdocs-cli 用 ``exec.LookPath("xdg-open")`` 找浏览器，
     * 而我们的 shim 正好 bind 到 guest 的 ``/usr/bin/xdg-open``。实测若 PATH 没有
     * 这个目录，CLI 会去 PATH 其它目录找，导致授权 URL 写不进 auth_url.txt。
     */
    const val RUNTIME_PATH: String = "/usr/bin:/system/bin:/system/xbin:/product/bin"

    /** 拼出 proot 启动参数；所有路径都必须是绝对路径。 */
    fun buildCommand(
        prootPath: String,
        kdocsPath: String,
        shimPath: String,
        resolvConfPath: String,
        args: List<String>,
        paramsFile: String? = null,
    ): List<String> {
        val command = mutableListOf<String>()
        command.add(prootPath)
        command.addAll(listOf("-b", "$resolvConfPath:/etc/resolv.conf"))
        command.addAll(listOf("-b", "$shimPath:/usr/bin/xdg-open"))
        command.add(kdocsPath)
        command.addAll(args)
        if (paramsFile != null) {
            command.addAll(listOf("--file", paramsFile))
        }
        return command
    }

    // ------------------------------------------------------------------
    // 批量执行（一次 proot 进程顺序跑一批 kdocs-cli 命令）
    // ------------------------------------------------------------------

    /**
     * 批量脚本交给的系统 shell。
     *
     * proot 默认用宿主根，因此 Android 上的 ``/system/bin/sh`` 一定可见；
     * 这比依赖 proot 内 guest 的 shell 更稳，也能在 Kotlin 侧提前探测缺失。
     */
    const val SYSTEM_SHELL: String = "/system/bin/sh"

    /** 单引号安全转义（POSIX sh）：内部 ' → '\''，含空格/引号的路径与参数原样传递。 */
    fun shellQuote(value: String): String = "'" + value.replace("'", "'\\''") + "'"

    /**
     * 生成批量执行脚本：逐条顺序执行 kdocs-cli。
     *
     * * 每条的 stdout/stderr 各自重定向到 outFile/errFile，Python 之后按文件读结果；
     * * 每条执行完立刻把 ``"<index>:rc:<code>"`` 追加到 metaFile —— 只有出现在
     *   meta 里的命令才算「真的执行过」，进程被杀时据此区分没轮到 vs 执行过；
     * * rc != 0 立即 break：批量路径**绝不自动重放**，降级/收尾由上层决定。
     *
     * 所有命令包在一轮 ``for`` 循环里，``break`` 才能真正终止后续命令（POSIX sh
     * 的 ``break`` 在循环外不会生效）；循环正常结束或被 break 时脚本退出码都是 0，
     * 因此进程级非零退出只可能来自 sh/proot 自身故障。
     *
     * kdocsPath / metaFile / args / paramsFile 全部经过 [shellQuote]；token 只存在于
     * params 文件，脚本与命令行都不会出现。
     */
    fun buildBatchScript(
        kdocsPath: String,
        metaFile: String,
        entries: List<BatchEntry>,
    ): String {
        val quotedMeta = shellQuote(metaFile)
        val script = StringBuilder()
        script.append("#!").append(SYSTEM_SHELL).append('\n')
        script.append("# WpsRuntime.runBatchJson 生成：路径均已单引号转义，勿手工编辑。\n")
        script.append("for _yikou_batch in 1; do\n")
        for ((index, entry) in entries.withIndex()) {
            script.append(shellQuote(kdocsPath))
            for (arg in entry.args) {
                script.append(' ').append(shellQuote(arg))
            }
            entry.paramsFile?.let { script.append(" --file ").append(shellQuote(it)) }
            script.append(" > ").append(shellQuote(entry.outFile))
            script.append(" 2> ").append(shellQuote(entry.errFile)).append('\n')
            script.append("rc=$?\n")
            script.append("printf '%s\\n' \"").append(index).append(":rc:\$rc\" >> ")
            script.append(quotedMeta).append('\n')
            script.append("if [ \"\$rc\" -ne 0 ]; then break; fi\n")
        }
        script.append("done\n")
        return script.toString()
    }

    /**
     * proot 启动参数：与单命令路径相同的 DNS/浏览器绑定，再交给系统 sh 执行脚本。
     *
     * ``proot -b <resolv>:/etc/resolv.conf -b <shim>:/usr/bin/xdg-open /system/bin/sh <script>``
     */
    fun buildBatchCommand(
        prootPath: String,
        shimPath: String,
        resolvConfPath: String,
        scriptPath: String,
    ): List<String> = listOf(
        prootPath,
        "-b", "$resolvConfPath:/etc/resolv.conf",
        "-b", "$shimPath:/usr/bin/xdg-open",
        SYSTEM_SHELL,
        scriptPath,
    )

    /** 授权 URL 只允许 http/https，防止 xdg shim 写入 file:// 等被拉起。 */
    fun isSupportedAuthUrl(url: String): Boolean {
        return url.startsWith("https://", ignoreCase = true) ||
            url.startsWith("http://", ignoreCase = true)
    }

    /**
     * 清洗 ConnectivityManager 读到的 DNS：去重、过滤 link-local / 带 zone 的地址；
     * 一个都没有时返回公共 fallback，保证 resolv.conf 不为空。
     */
    fun normalizeDnsServers(candidates: List<String>): List<String> {
        val result = LinkedHashSet<String>()
        for (candidate in candidates) {
            val host = candidate.trim()
            if (host.isEmpty()) continue
            if (host.contains('%')) continue
            if (host.startsWith("fe80:", ignoreCase = true)) continue
            result.add(host)
        }
        return if (result.isEmpty()) DEFAULT_DNS else result.toList()
    }

    /** 写 resolv.conf 的格式；注意写入前必须过滤掉带 zone 的 IPv6 link-local。 */
    fun composeResolvConf(dnsServers: List<String>): String {
        val lines = dnsServers
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
            .map { "nameserver $it" }
            .toMutableList()
        lines.add("options timeout:2 attempts:2")
        return lines.joinToString("\n", postfix = "\n")
    }

    /**
     * 把 proot / CLI 的非零退出与 stderr 映射为设计文档 §3.7 的 errorCode。
     * 只做保守判断；拿不准时返回 RUNTIME_CRASHED，调用方仍会展示原始 stderr。
     */
    fun classifyCliFailure(
        exitCode: Int,
        stdout: String,
        stderr: String,
        timedOut: Boolean,
    ): String? {
        if (timedOut) return "TIMEOUT"
        val combined = (stderr + "\n" + stdout).lowercase()
        if (combined.contains("bad system call") || combined.contains("sig sys")) {
            return "SECCOMP_BLOCKED"
        }
        if (combined.contains("x509") ||
            combined.contains("certificate signed by unknown") ||
            combined.contains("tls: failed to verify certificate")
        ) {
            return "TLS_CA_FAILED"
        }
        if (combined.contains("lookup ") &&
            (combined.contains("refused") || combined.contains("no such host") ||
                combined.contains("i/o timeout"))
        ) {
            return "DNS_FAILED"
        }
        if (exitCode != 0) return "RUNTIME_CRASHED"
        return null
    }
}
