package com.videodl.app

import android.app.Application
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.FileProvider
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/** GitHub 上的新版本。[sections]：分好组的更新内容（新功能 / 改进 / 修复，标题为空 = 没分组的普通列表）；
 *  [mirror]：下载镜像上同一个安装包的地址；[digest]：安装包的 sha256（GitHub 给的，没有就是空）；
 *  [accelerated]：github.akams.cn 的加速地址（可以有好几个，下载前自动测速）；[raw]：android_bridge.app_check 的原文 */
data class AppRelease(val version: String, val page: String, val download: String,
                      val sections: List<Pair<String, List<String>>> = emptyList(), val published: String = "", val size: Long = 0,
                      val mirror: String = "", val name: String = "", val digest: String = "",
                      val accelerated: List<String> = emptyList(), val raw: String = "") {
    /** 能在软件里下载：知道校验值，下完能核对 */
    val direct get() = digest.isNotEmpty() && download.isNotEmpty() && name.endsWith(".apk")

    companion object {
        fun of(r: JSONObject): AppRelease? {
            val v = r.optString("version").ifEmpty { return null }
            val secs = r.optJSONArray("sections")?.let { a ->
                List(a.length()) { i ->
                    val o = a.getJSONObject(i)
                    val items = o.optJSONArray("items")
                    o.optString("title") to List(items?.length() ?: 0) { items!!.getString(it) }
                }
            }.orEmpty()
            val acc = r.optJSONArray("accelerated")?.let { a -> List(a.length()) { a.optString(it) } }
                ?.filter { it.isNotEmpty() }.orEmpty()
            return AppRelease(v, r.optString("page"), r.optString("download"), secs, r.optString("published"), r.optLong("size"),
                r.optString("mirror"), r.optString("name"), r.optString("digest"), acc, r.toString())
        }
    }
}

/**
 * 应用内更新：在软件里下载新版安装包 → 核对 GitHub 给的 sha256 → 交给手机自带的安装程序。
 *
 * 2.8.0 以前是打开浏览器去下。下载途中断过的安装包大小看着对、内容是坏的，手机只会说「没有签名文件」「缺乏开发者证书」
 * 「软件包无效」，用户看不出是没下完整，以为是软件没签名（2026-12 很多人反馈）。在这里下的，核对不通过就不给装。
 *
 * 下载由前台服务保持运行（切到别的 App、锁屏也继续），也归流量保护管（[NetGuard]）。没下完的留着，下次接着下。
 * 状态只在主线程改。
 */
object AppUpdate {
    private const val TAG = "app-update"
    /** 通知「新版本已经下好」点了以后发给 MainActivity 的 */
    const val ACTION_INSTALL = "com.videodl.app.INSTALL_UPDATE"
    private const val READY = "update_ready"            // 设置里记着：已经下好、核对过的版本（app_check 的原文）
    private const val ASKED_AT = "update_asked_at"      // 设置里记着：什么时候去开「允许安装应用」的

    enum class Phase { IDLE, DOWNLOADING, HELD, READY, FAILED }

    var phase by mutableStateOf(Phase.IDLE)
        private set
    /** 正在更新到的版本 */
    var release by mutableStateOf<AppRelease?>(null)
        private set
    var done by mutableLongStateOf(0L)
        private set
    var total by mutableLongStateOf(0L)
        private set
    var speed by mutableLongStateOf(0L)
        private set
    /** 现在在做什么（「正在连接」「正在核对」）；正在收数据时是空的 */
    var note by mutableStateOf("")
        private set
    var error by mutableStateOf("")
        private set
    /** 从手机的安装界面回来了，还是旧版本：没装上，或者点了取消 */
    var returned by mutableStateOf(false)
        private set
    /** 手机允许本软件安装应用了没有（设置里的「安装未知应用」） */
    var allowed by mutableStateOf(true)
        private set

    /** 更新窗口开着：下好了直接弹安装界面。没开着就只提醒，不打断正在做的事 */
    var dialogOpen = false
    var onMessage: ((String) -> Unit)? = null
    /** 正在抓评论吗（MainViewModel 填） */
    var commenting: () -> Boolean = { false }

    private lateinit var app: Application
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val main = Handler(Looper.getMainLooper())
    private var job: Job? = null
    private var cb: DownloadCallback? = null
    private var run = 0                     // 第几次下载：取消以后旧的那次还可能发来进度，不算
    private var file: File? = null
    private var visible = false             // App 在前台
    private var exempt = false              // 用户同意用流量下这个安装包
    private var mirrorOk = true             // 上次下的核对没通过：下一次只从 GitHub 下
    private var tapped = false              // 点了通知「新版本已经下好」，等界面到前台（onResume）再接着装
    private var opening = false             // 正在打开手机的安装界面：连点两下「安装」不开两个
    private var opened = false              // 已经打开过手机的安装界面

    private val prefs get() = app.getSharedPreferences("settings", Context.MODE_PRIVATE)
    private val dir get() = File(app.cacheDir, "update")

    val active get() = phase == Phase.DOWNLOADING
    /** 流量保护让它等着 */
    val held get() = phase == Phase.HELD
    val remaining get() = maxOf(0L, (if (total > 0) total else release?.size ?: 0L) - done)
    val fraction get() = (if (total > 0) total else release?.size ?: 0L).let { if (it > 0) (done.toFloat() / it).coerceIn(0f, 1f) else 0f }

    /** 界面上这个版本处在哪一步（正在弄的是别的版本时，当作还没开始） */
    fun phaseOf(rel: AppRelease) = if (release?.version == rel.version) phase else Phase.IDLE

    /** 打开 App 时：上次下好还没装的接着用；清掉用不上的安装包 */
    fun attach(ctx: Application) {
        if (::app.isInitialized) return
        app = ctx
        val current = version()
        val rel = runCatching { AppRelease.of(JSONObject(prefs.getString(READY, "").orEmpty())) }.getOrNull()
        val f = rel?.let { File(dir, it.name) }
        if (rel != null && f != null && newer(rel.version, current) && f.length() == rel.size) {
            release = rel
            file = f
            done = rel.size
            total = rel.size
            phase = Phase.READY
            allowed = app.packageManager.canRequestPackageInstalls()
        } else if (prefs.contains(READY)) prefs.edit().remove(READY).apply()
        scope.launch(Dispatchers.IO) { clean(current) }
    }

    /** 删掉不比现在新的（已经装好了）。更新的留着：没下完的还能接着下 */
    private fun clean(current: String) {
        dir.listFiles()?.forEach { f ->
            val v = Regex("""^LinkDownloader-(\d+(?:\.\d+)*)-android\.apk""").find(f.name)?.groupValues?.get(1)
            if (v == null || !newer(v, current)) f.delete()
        }
    }

    private fun version() = runCatching { app.packageManager.getPackageInfo(app.packageName, 0).versionName }.getOrNull().orEmpty()

    internal fun newer(a: String, b: String): Boolean {
        val x = a.split('.').map { it.toIntOrNull() ?: 0 }
        val y = b.split('.').map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(x.size, y.size)) {
            val d = (x.getOrElse(i) { 0 }).compareTo(y.getOrElse(i) { 0 })
            if (d != 0) return d > 0
        }
        return false
    }

    /** 联网查到了新版本：手里下好的、没下成的是更旧的那个，就不要了 */
    fun onChecked(rel: AppRelease) {
        val old = release ?: return
        if (old.version == rel.version || active || held) return
        Notifier.cancelUpdateReady(app)
        prefs.edit().remove(READY).apply()
        file?.delete()
        file = null
        release = null
        phase = Phase.IDLE
    }

    // ------------------------------------------------------------ 下载

    /** 点了「下载并安装」「重试」 */
    fun start(rel: AppRelease) {
        if (release?.version != rel.version) {
            cb?.cancelled = true            // 正在下的是更旧的版本：换成这个
            done = 0
            total = 0
            mirrorOk = true
        } else if (active) return
        Notifier.cancelUpdateReady(app)     // 上次的「没有下成」
        release = rel
        error = ""
        returned = false
        if (NetGuard.blocked && !exempt) {
            phase = Phase.HELD
            NetGuard.held()         // 问一下要不要用流量（设置里选了「只用 Wi-Fi」的不问，窗口里写着）
        } else download(rel)
    }

    private fun download(rel: AppRelease) {
        phase = Phase.DOWNLOADING
        speed = 0
        note = "正在连接"
        val before = job
        val mirror = mirrorOk
        mirrorOk = true                     // 只管这一次：连不上 GitHub 的话，再点「重试」又能用镜像
        val n = ++run
        val c = DownloadCallback { d, t, s, stage ->
            main.post { if (n == run && active) { done = d; if (t > 0) total = t; speed = s; note = stage } }
        }
        cb = c
        DownloadService.start(app)
        job = scope.launch {
            before?.join()          // 刚取消的那次还没停干净：等它停了再开始，两次写的是同一个文件
            if (c.cancelled) return@launch
            val r = withContext(Dispatchers.IO) {
                runCatching { PyBridge.appDownload(rel.raw, dir.path, c, mirror) }
                    .getOrElse { JSONObject().put("error", it.message ?: "未知错误") }
            }
            if (c.cancelled) return@launch
            val path = r.optString("path")
            if (path.isEmpty()) {
                if (r.optBoolean("bad")) { mirrorOk = false; done = 0 }
                fail(r.optString("error"))
                return@launch
            }
            val f = File(path)
            val bad = withContext(Dispatchers.IO) { problem(f) }
            if (c.cancelled) return@launch
            if (bad.isNotEmpty()) { f.delete(); done = 0; fail(bad); return@launch }
            file = f
            speed = 0
            note = ""
            phase = Phase.READY
            prefs.edit().putString(READY, rel.raw).apply()
            allowed = app.packageManager.canRequestPackageInstalls()
            Log.i(TAG, "下好并核对过：${rel.version}")
            if (visible && dialogOpen) {
                if (interrupts().isEmpty()) install(app)        // 有没下完的：窗口里写着，让用户自己点「安装」
            } else {
                Notifier.updateReady(app, rel.version)
                if (visible) onMessage?.invoke("新版本 ${rel.version} 已经下好，点首页顶部的提示条安装")
            }
        }
    }

    private fun fail(text: String) {
        Log.w(TAG, "没有更新成：$text")
        speed = 0
        error = text
        phase = Phase.FAILED
        if (!visible) release?.let { Notifier.updateFailed(app, it.version) }
    }

    /** 点了「取消」：没下完的留着，下次接着下 */
    fun cancel() {
        cb?.cancelled = true
        speed = 0
        if (active || held) phase = Phase.IDLE
    }

    // ------------------------------------------------------------ 流量保护（NetGuard 调用）

    /** 换到移动数据了：先停下。返回有没有停。已经下完、正在核对的不用停 */
    fun pauseForNet(): Boolean {
        if (!active || exempt || total > 0 && done >= total) return false
        cb?.cancelled = true
        speed = 0
        phase = Phase.HELD
        return true
    }

    /** 连回 Wi-Fi，或者用户同意用流量：接着下。返回有没有接着下 */
    fun resumeFromNet(): Boolean {
        val rel = release ?: return false
        if (!held || NetGuard.blocked && !exempt) return false
        download(rel)
        return true
    }

    /** 用户同意用流量下这个安装包 */
    fun allowMetered() { if (held) exempt = true }

    /** 连上 Wi-Fi 一阵子了：下次换到移动数据重新问 */
    fun forgetConsent() { exempt = false }

    // ------------------------------------------------------------ 安装

    /** 安装时手机会把软件关掉：有没做完的就返回要提醒用户的话（视频、评论、上传不保存，重开就没有了；网盘、种子的还能接着下） */
    fun interrupts(): String {
        val videos = DownloadRepo.tasks.count { it.active || it.status == TaskStatus.PAUSED }
        return when {
            videos > 0 -> "还有 $videos 个视频没下完。安装时软件会关掉，它们要重新下载，建议下完再装。"
            commenting() -> "评论还没抓完。安装时软件会关掉，要重新抓，建议抓完再装。"
            CloudKeepAlive.pending > 0 -> "还有文件没传到谷歌云盘。安装时软件会关掉，它们要重新上传，建议传完再装。"
            PanEngine.activeCount > 0 -> "正在下载的网盘文件、种子会停下来，装好以后打开软件会接着下。"
            else -> ""
        }
    }

    /** 交给手机安装之前看一遍这个安装包，装不上的先说清楚原因；没问题返回空的 */
    private fun problem(f: File): String {
        val pm = app.packageManager
        @Suppress("DEPRECATION")            // 安卓 10 要带上 GET_SIGNATURES，才会去读安装包里的证书
        val flags = PackageManager.GET_SIGNING_CERTIFICATES or PackageManager.GET_SIGNATURES
        val info = runCatching { pm.getPackageArchiveInfo(f.path, flags) }.getOrNull()
            ?: return "手机读不出下载的这个安装包，已经删掉。请重试，或者用浏览器下载。"
        val me = pm.getPackageInfo(app.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
        if (info.packageName != me.packageName || info.longVersionCode <= me.longVersionCode)
            return "下载的这个安装包不是新版本，没有安装。过一会儿再试，或者到 GitHub 上看看。"
        val mine = certificates(me)
        val its = certificates(info)
        if (mine.isNotEmpty() && its.isNotEmpty() && mine.none { it in its })
            return "现在装着的是别人重新打包过的版本（签名和官方的不一样），手机不让直接换成官方的。要先卸载再装官方版，" +
                "卸载会清掉登录信息、设置和历史记录，下好的视频还在。"
        return ""
    }

    private fun certificates(p: PackageInfo): Set<String> {
        val s = p.signingInfo ?: return emptySet()
        val all = if (s.hasMultipleSigners()) s.apkContentsSigners else s.signingCertificateHistory
        return all.orEmpty().map { it.toCharsString() }.toSet()
    }

    private fun sha256(f: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        f.inputStream().use { s ->
            val buf = ByteArray(1 shl 18)
            while (true) { val n = s.read(buf); if (n < 0) break; md.update(buf, 0, n) }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    /** 点了「安装」：先要有手机的允许，没有就带用户去开 */
    fun install(ctx: Context) {
        if (phase != Phase.READY) return
        allowed = app.packageManager.canRequestPackageInstalls()
        if (allowed) { openInstaller(ctx); return }
        // 打开开关以后，有的手机会把本软件关掉重开，所以记在设置里，回来（或者重开）以后接着装
        prefs.edit().putLong(ASKED_AT, System.currentTimeMillis()).commit()
        val page = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${app.packageName}"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (runCatching { ctx.startActivity(page) }.isFailure) {
            prefs.edit().remove(ASKED_AT).apply()
            openInstaller(ctx)              // 个别手机没有这一页：安装程序自己会问
        }
    }

    private fun openInstaller(ctx: Context) {
        val f = file ?: return
        val rel = release ?: return
        if (opening) return
        opening = true
        scope.launch {
            // 下好以后可能过了几天才装：再核对一遍，装的就是核对过的那个文件
            val good = withContext(Dispatchers.IO) { f.isFile && runCatching { sha256(f) }.getOrNull() == rel.digest }
            if (!good) {
                prefs.edit().remove(READY).apply()
                f.delete()
                file = null
                done = 0
                opening = false
                fail("下好的安装包不见了或者坏了（可能被清理缓存清掉了），请重新下载。")
                return@launch
            }
            Notifier.cancelUpdateReady(app)
            val uri = FileProvider.getUriForFile(app, "${app.packageName}.update", f)
            val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            opened = runCatching { ctx.startActivity(view) }.onFailure { Log.w(TAG, "打不开安装界面", it) }.isSuccess
            if (!opened) fail("打不开手机的安装界面，请用浏览器下载安装包。")
            delay(1000)                     // 安装界面要过一会儿才盖上来
            opening = false
        }
    }

    /** 点了通知「新版本已经下好」。这时界面还没到前台，等 [onResume] 再开始：现在就去开「允许安装应用」的话，
     *  紧跟着的 onResume 会当成已经开好回来了，等真的开好回来就不会接着装 */
    fun tapNotice() { tapped = true }

    /** 回到 App。返回要不要打开更新窗口（点了通知进来的，或者刚去开了「允许安装应用」） */
    fun onResume(ctx: Context): Boolean {
        visible = true
        val notice = tapped
        val came = opened                   // 刚从手机的安装界面回来
        tapped = false
        opened = false
        if (phase != Phase.READY) return notice
        allowed = app.packageManager.canRequestPackageInstalls()
        val asked = prefs.getLong(ASKED_AT, 0)
        if (asked > 0) prefs.edit().remove(ASKED_AT).apply()
        val back = System.currentTimeMillis() - asked < 10 * 60_000
        if (back && allowed || notice && interrupts().isEmpty()) install(ctx)
        else if (came) returned = true
        return notice || back
    }

    fun onPause() { visible = false }
}

// ================================================================ 界面

/** 「2026-11-10T08:00:00Z」→「11 月 10 日」（按手机的时区） */
private fun fmtPublished(iso: String): String = runCatching {
    val t = java.time.Instant.parse(iso).atZone(java.time.ZoneId.systemDefault())
    "${t.monthValue} 月 ${t.dayOfMonth} 日"
}.getOrDefault("")

/** 首页顶部提示条、设置里显示的一句话 */
fun updateBanner(rel: AppRelease): String = when (AppUpdate.phaseOf(rel)) {
    AppUpdate.Phase.DOWNLOADING -> "正在下载新版本 ${rel.version} · ${(AppUpdate.fraction * 100).toInt()}%"
    AppUpdate.Phase.HELD -> "新版本 ${rel.version} · 等连上 Wi-Fi 再下载"
    AppUpdate.Phase.READY -> "新版本 ${rel.version} 已经下好 · 安装"
    AppUpdate.Phase.FAILED -> "新版本 ${rel.version} 没有下成 · 查看"
    AppUpdate.Phase.IDLE -> "新版本 ${rel.version} · 查看"
}

/**
 * 更新窗口（和电脑版同一个结构）：顶部星芒 + 「链接解析下载器 x.y.z」+ 一行灰色小字（当前版本 · 发布日期 · 安装包大小）；
 * 中间是按「新功能 / 改进 / 修复」分组的更新内容，内容多时在窗口里滚动，不截断；
 * 底部跟着 [AppUpdate] 走到哪一步变：下载并安装 → 进度 → 安装；下不成时可以重试或者用浏览器下载。
 * 横屏、分屏、系统字体调得很大时地方不够：说明（[UpdateStatus]）挪到滚动区最上面，按钮始终看得见。
 */
@Composable
internal fun AppUpdateDialog(vm: MainViewModel) {
    val ctx = LocalContext.current
    val rel = vm.appRelease ?: return
    val u = AppUpdate
    val phase = u.phaseOf(rel)
    val close = { vm.showAppUpdate = false }
    val tight = LocalConfiguration.current.let { it.screenHeightDp / it.fontScale < 560 }
    DisposableEffect(Unit) { u.dialogOpen = true; onDispose { u.dialogOpen = false } }
    Dialog(onDismissRequest = close, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(shape = RoundedCornerShape(24.dp), color = P.surface, border = BorderStroke(1.dp, P.border),
            modifier = Modifier.padding(horizontal = 22.dp).fillMaxWidth()) {
            Column(Modifier.padding(start = 22.dp, end = 22.dp, top = 22.dp, bottom = 12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Spark(34.dp)
                    Spacer(Modifier.width(14.dp))
                    Column {
                        Text("链接解析下载器 ${rel.version}", fontFamily = Serif, fontSize = 21.sp, color = P.text)
                        Text(listOf("当前 ${vm.appVersion}", fmtPublished(rel.published).let { if (it.isEmpty()) "" else "发布于 $it" },
                            if (rel.size > 0) "安装包 ${fmtSize(rel.size)}" else "").filter { it.isNotEmpty() }.joinToString(" · "),
                            fontSize = 12.sp, lineHeight = 17.sp, color = P.text3)
                    }
                }
                Spacer(Modifier.height(14.dp))
                Box(Modifier.fillMaxWidth().height(1.dp).background(P.border))
                Column(Modifier.weight(1f, fill = false).heightIn(max = 420.dp)
                    .verticalScroll(key(phase, u.returned) { rememberScrollState() }).padding(vertical = if (tight) 2.dp else 12.dp)) {
                    if (tight) {
                        UpdateStatus(rel, phase)
                        Spacer(Modifier.height(16.dp))
                    }
                    if (rel.sections.isEmpty()) Text("这个版本没有写更新内容，可以到 GitHub 查看完整说明。", fontSize = 14.sp, color = P.text3)
                    rel.sections.forEachIndexed { i, (title, items) ->
                        if (title.isNotEmpty()) Text(title, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = P.text,
                            modifier = Modifier.padding(top = if (i == 0) 0.dp else 12.dp, bottom = 4.dp))
                        items.forEach { item ->
                            Row(Modifier.padding(vertical = 3.dp)) {
                                Text("•", fontSize = 14.sp, color = P.text3, modifier = Modifier.width(16.dp))
                                Text(richText(item), fontSize = 14.sp, lineHeight = 21.sp, color = P.text2)
                            }
                        }
                    }
                    Text("在 GitHub 查看完整说明", fontSize = 13.sp, color = P.accent,
                        modifier = Modifier.padding(top = 12.dp).clickable { openWeb(ctx, rel.page) })
                }
                Box(Modifier.fillMaxWidth().height(1.dp).background(P.border))
                if (!tight) UpdateStatus(rel, phase)
                Buttons {
                    when (phase) {
                        AppUpdate.Phase.IDLE -> {
                            TextButton(onClick = { vm.skipAppVersion() }) { Text("跳过此版本", color = P.text3, fontSize = 13.sp) }
                            Spacer(Modifier.weight(1f))
                            TextButton(onClick = close) { Text("以后再说", color = P.text2) }
                            if (rel.direct) PrimaryButton("下载并安装", icon = LineIcons.Download) { vm.startUpdate(rel) }
                        }
                        AppUpdate.Phase.DOWNLOADING -> {
                            Spacer(Modifier.weight(1f))
                            TextButton(onClick = { u.cancel() }) { Text("取消", color = P.text2) }
                            OutlineButton("在后台下载", onClick = close)
                        }
                        AppUpdate.Phase.HELD -> {
                            TextButton(onClick = { u.cancel() }) { Text("取消", color = P.text3, fontSize = 13.sp) }
                            Spacer(Modifier.weight(1f))
                            TextButton(onClick = close) { Text("等 Wi-Fi", color = P.text2) }
                            PrimaryButton("用流量下载") { NetGuard.continueUpdate() }
                        }
                        AppUpdate.Phase.READY -> {
                            Spacer(Modifier.weight(1f))
                            TextButton(onClick = close) { Text("以后再说", color = P.text2) }
                            PrimaryButton("安装") { u.install(ctx) }
                        }
                        AppUpdate.Phase.FAILED -> {
                            Spacer(Modifier.weight(1f))
                            TextButton(onClick = close) { Text("以后再说", color = P.text2) }
                            PrimaryButton("重试", icon = LineIcons.Refresh) { vm.startUpdate(rel) }
                        }
                    }
                }
            }
        }
    }
}

/** 走到哪一步了、接下来怎么办：进度、提醒、出错的原因、用浏览器下载的退路 */
@Composable
private fun UpdateStatus(rel: AppRelease, phase: AppUpdate.Phase) {
    val ctx = LocalContext.current
    val u = AppUpdate
    when (phase) {
        AppUpdate.Phase.IDLE -> {
            Hint(if (rel.direct) "在软件里下载，GitHub 官方和 github.akams.cn 加速节点自动测速，用快的那个；" +
                "核对过安装包没有下坏，再交给手机安装。设置、登录、历史记录都还在。"
                 else "GitHub 没有给出这个安装包的校验值，没法核对有没有下坏，请用浏览器下载。")
            BrowserLinks(ctx, rel)
        }
        AppUpdate.Phase.DOWNLOADING -> {
            val size = if (u.total > 0) u.total else rel.size
            LinearProgressIndicator(progress = { u.fraction }, Modifier.padding(top = 14.dp).fillMaxWidth().clip(CircleShape),
                color = P.brand, trackColor = P.subtle)
            Hint(u.note.ifEmpty { "正在下载 ${(u.fraction * 100).toInt()}%" } +
                (if (size > 0 && u.done > 0) " · ${fmtSize(u.done)} / ${fmtSize(size)}" else "") +
                (if (u.speed > 0) " · ${fmtSize(u.speed)}/s" else ""))
        }
        AppUpdate.Phase.HELD ->
            Hint("现在用的是移动数据，先不下载" + (if (u.remaining > 0) "（还有 ${fmtSize(u.remaining)}）" else "") +
                "。连上 Wi-Fi 以后自动${if (u.done > 0) "接着下" else "开始"}。")
        AppUpdate.Phase.READY -> {
            val stops = u.interrupts()
            if (stops.isNotEmpty()) Hint(stops, P.warn)
            Hint("安装包下好了，核对过没有问题。" + if (!u.allowed)
                "第一次要先允许本软件安装应用：点「安装」，在打开的手机设置里打开开关，再返回，就会接着装。" else "")
            if (u.returned) Hint("还没装上？手机问要不要继续（未知来源、未验证、风险提示）时，选继续安装；说空间不够就先清理一些再装。" +
                "还是不行，用浏览器下载一份试试：")
            if (u.returned || !u.allowed) BrowserLinks(ctx, rel)
        }
        AppUpdate.Phase.FAILED -> {
            Hint(u.error, P.err)
            BrowserLinks(ctx, rel)
        }
    }
}

@Composable
private fun Hint(text: String, color: Color = P.text3) =
    Text(text, fontSize = 13.sp, lineHeight = 19.sp, color = color, modifier = Modifier.padding(top = 10.dp))

/** 按钮排成一行；系统字体调得很大时一行放不下就换行（以前「下载」被挤得只剩一个「下」字） */
@Composable
private fun Buttons(content: @Composable androidx.compose.foundation.layout.FlowRowScope.() -> Unit) =
    FlowRow(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(4.dp, Alignment.End),
        itemVerticalAlignment = Alignment.CenterVertically, content = content)

/** 软件里下不成时的退路：打开浏览器去下。三个地址是同一个安装包；加速节点由 github.akams.cn 提供 */
@Composable
private fun BrowserLinks(ctx: Context, rel: AppRelease) {
    FlowRow(Modifier.padding(top = 4.dp), itemVerticalAlignment = Alignment.CenterVertically) {
        Text("用浏览器下载：", fontSize = 13.sp, color = P.text3)
        val links = listOf("GitHub" to rel.download.ifEmpty { rel.page }, "加速" to rel.accelerated.firstOrNull().orEmpty(),
            "镜像" to rel.mirror)
        for ((name, url) in links) if (url.isNotEmpty())
            Text(name, fontSize = 13.sp, color = P.accent, modifier = Modifier.clip(RoundedCornerShape(6.dp))
                .clickable { openDownload(ctx, url) }.padding(horizontal = 8.dp, vertical = 6.dp))
    }
}
