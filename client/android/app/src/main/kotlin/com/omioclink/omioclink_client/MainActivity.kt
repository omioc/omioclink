package com.omioclink.omioclink_client

import android.content.Intent
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

/**
 * 通话保活和浏览器登录返回都需要接入 Android 生命周期，因此在这里桥接 Flutter。
 *
 * 为什么放在原生而不是引一个保活插件：只有三行调用（start/stop），加一个依赖
 * 反而要跟着它的生命周期策略走；这里由 Dart 侧在进房/离房时精确控制。
 */
class MainActivity : FlutterActivity() {
    private var externalLoginChannel: MethodChannel? = null
    private var pendingExternalCallback: String? = null

    private fun externalCallback(intent: Intent?): String? {
        val uri = intent?.data ?: return null
        return if (uri.scheme == "omioclink" && uri.host == "oauth" && uri.path == "/complete") {
            uri.toString()
        } else null
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        // URI 只传递一次性返回凭证；Dart 仍需校验会话并向服务端领取登录结果。
        externalCallback(intent)?.let { callback ->
            pendingExternalCallback = callback
            externalLoginChannel?.invokeMethod("callback", callback)
        }
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        externalLoginChannel = MethodChannel(
            flutterEngine.dartExecutor.binaryMessenger, "omioclink/external_login"
        )
        // 初始 Intent 可能早于 Dart 登录流程就绪，暂存后由恢复的会话主动领取。
        pendingExternalCallback = externalCallback(intent)
        externalLoginChannel?.setMethodCallHandler { call, result ->
            if (call.method == "takeCallback") {
                val callback = pendingExternalCallback
                pendingExternalCallback = null
                result.success(callback)
            } else result.notImplemented()
        }
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL)
            .setMethodCallHandler { call, result ->
                when (call.method) {
                    "start" -> {
                        // 必须在应用可见时调用：Android 12+ 禁止从后台启动前台服务
                        startService(Intent(this, CallForegroundService::class.java))
                        result.success(null)
                    }
                    "stop" -> {
                        stopService(Intent(this, CallForegroundService::class.java))
                        result.success(null)
                    }
                    else -> result.notImplemented()
                }
            }
    }

    companion object {
        /// 与 Dart 侧 `CallKeepalive` 里的通道名保持一致。
        private const val CHANNEL = "omioclink/keepalive"
    }
}
