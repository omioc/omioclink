import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:window_manager/window_manager.dart';

import '../core/app_log.dart';
import '../core/app_paths.dart';
import '../core/l10n_ext.dart';
import '../core/platform.dart';
import 'api_client.dart';
import 'models.dart';

/// 浏览器交回一次性凭证后，客户端还须用独立会话密钥领取令牌。
class ExternalLoginFlow {
  ExternalLoginFlow({
    required this.api,
    Future<bool> Function(Uri)? openBrowser,
    bool? desktop,
    MethodChannel? callbackChannel,
    String? pendingPath,
    this.pollInterval = const Duration(seconds: 2),
  }) : _openBrowser = openBrowser ?? _launch,
       _desktop = desktop ?? isDesktopPlatform,
       _callbackChannel = callbackChannel ?? (Platform.isAndroid ? _androidChannel : null),
       _pendingPath = pendingPath ?? _androidPendingPath;

  final ApiClient api;
  final Future<bool> Function(Uri) _openBrowser;
  final bool _desktop;
  final MethodChannel? _callbackChannel;
  final String? _pendingPath;
  final Duration pollInterval;
  final _cancelled = Completer<void>();
  static const _androidChannel = MethodChannel('omioclink/external_login');
  String? _completionCode;
  String? _providerId;
  ExternalLoginSession? _session;
  DateTime? _deadline;
  HttpServer? _listener;
  Future<void> _pendingWrite = Future<void>.value();
  Future<void>? _cancellation;

  static String? get _androidPendingPath =>
      Platform.isAndroid ? AppPaths.join('external_login.json') : null;

  /// 只恢复本机发起且仍在有效期内的会话，不从浏览器 URI 创建登录状态。
  static Future<ExternalLoginFlow?> restore({
    required ApiClient api,
    String? pendingPath,
    MethodChannel? callbackChannel,
  }) async {
    final path = pendingPath ?? _androidPendingPath;
    if (path == null) return null;
    final file = File(path);
    try {
      if (!await file.exists()) return null;
      if (await file.length() > 16384) throw const FormatException();
      final data = jsonDecode(await file.readAsString()) as Map<String, dynamic>;
      final deadline = DateTime.fromMillisecondsSinceEpoch(data['expiresAt'] as int);
      final remaining = deadline.difference(DateTime.now());
      final session = ExternalLoginSession.fromJson(data);
      final completion = data['completion'] as String?;
      final provider = data['providerId'] as String?;
      if (data['endpoint'] != api.endpoint.toString() || remaining <= Duration.zero ||
          remaining > const Duration(minutes: 5) || session.id.length < 16 ||
          session.id.length > 64 || session.secret.length < 32 || session.secret.length > 128 ||
          completion != null && (completion.length < 32 || completion.length > 128) ||
          provider != null && (provider.isEmpty || provider.length > 32)) {
        throw const FormatException();
      }
      return ExternalLoginFlow(api: api, desktop: false, pendingPath: path,
        callbackChannel: callbackChannel)
        .._session = session
        .._deadline = deadline
        .._providerId = provider
        .._completionCode = completion;
    } on Object {
      // 过期、损坏或属于另一服务器的状态不能参与当前登录。
      try {
        if (await file.exists()) await file.delete();
      } on FileSystemException catch (error) {
        AppLog.warn('清除无效第三方登录会话失败', error: error);
      }
      return null;
    }
  }

  Future<void> _savePending() {
    final path = _pendingPath;
    if (path == null) return Future<void>.value();
    final write = _pendingWrite.then((_) async {
      final session = _session;
      if (cancelled || session == null || _deadline == null) return;
      // 打开浏览器之前落盘，Activity 或进程被回收后仍保有独立的领取凭证。
      await File(path).writeAsString(jsonEncode({
        'endpoint': api.endpoint.toString(), 'id': session.id, 'secret': session.secret,
        'providerId': _providerId,
        'authorizationUrl': session.authorizationUrl.toString(), 'expiresIn': session.expiresIn,
        'expiresAt': _deadline!.millisecondsSinceEpoch, 'completion': _completionCode,
      }), flush: true);
    });
    _pendingWrite = write.catchError((Object _) {});
    return write;
  }

  static Future<bool> _launch(Uri uri) =>
      launchUrl(uri, mode: LaunchMode.externalApplication);

  bool get cancelled => _cancelled.isCompleted;
  String? get providerId => _providerId;

  Future<bool> _acceptReturn(Uri uri) async {
    final completion = uri.queryParameters['completion'];
    if (cancelled || _session == null || uri.path != '/oauth/complete' &&
        !(uri.scheme == 'omioclink' && uri.host == 'oauth' && uri.path == '/complete') ||
        uri.queryParameters['session'] != _session!.id || completion == null ||
        completion.length < 32 || completion.length > 128) {
      return false;
    }
    _completionCode = completion;
    try {
      await _savePending();
    } on Object catch (error) {
      AppLog.warn('保存第三方登录回调失败', error: error);
    }
    return true;
  }

  Future<void> cancel() => _cancellation ??= _cancel();

  Future<void> _cancel() async {
    if (!cancelled) _cancelled.complete();
    await _closeListener();
    await _pendingWrite;
    final path = _pendingPath;
    if (path != null) {
      try {
        final file = File(path);
        if (await file.exists()) await file.delete();
      } on FileSystemException catch (error) {
        AppLog.warn('清除第三方登录会话失败', error: error);
      }
    }
    final session = _session;
    if (session != null) {
      try {
        await api.cancelExternalLogin(session);
      } on Object {
        // 本机取消立即生效；断网时服务端会话仍会自行过期。
      }
    }
  }

  Future<void> _closeListener() async {
    final listener = _listener;
    _listener = null;
    await listener?.close(force: true);
  }

  Future<void> _readPendingCallback() async {
    final channel = _callbackChannel;
    if (channel == null) return;
    final callback = await channel.invokeMethod<String>('takeCallback');
    final uri = callback == null ? null : Uri.tryParse(callback);
    if (uri != null) await _acceptReturn(uri);
  }

  Future<AuthSession?> run(String providerId) {
    _providerId = providerId;
    return _run(providerId);
  }

  Future<AuthSession?> resume() => _run(null);

  Future<AuthSession?> _run(String? providerId) async {
    try {
      var returnUri = 'omioclink://oauth/complete';
      if (!_desktop && _callbackChannel != null) {
        _callbackChannel.setMethodCallHandler((call) async {
          if (call.method == 'callback' && call.arguments is String) {
            final uri = Uri.tryParse(call.arguments as String);
            if (uri != null) await _acceptReturn(uri);
          }
        });
      }
      if (_desktop) {
        final listener = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
        _listener = listener;
        returnUri = 'http://127.0.0.1:${listener.port}/oauth/complete';
        listener.listen((request) async {
          final valid = request.method == 'GET' && await _acceptReturn(request.uri);
          request.response.headers.set('Cache-Control', 'no-store');
          if (valid) {
            // 204 让这次导航不生效：凭证已经收到，浏览器留在子账号管理页而不是停在空白页。
            request.response.statusCode = HttpStatus.noContent;
            await request.response.close();
            await _focus();
            return;
          }
          request.response.statusCode = HttpStatus.notFound;
          request.response.headers.contentType = ContentType.text;
          request.response.write(appL10n.externalReturnInvalid);
          await request.response.close();
        });
      }
      if (cancelled) return null;
      if (_session == null) {
        if (providerId == null) return null;
        final session = await api.startExternalLogin(providerId, returnUri);
        _session = session;
        _deadline = DateTime.now().add(Duration(seconds: session.expiresIn));
        if (cancelled) {
          // 取消可能早于 start 响应，补撤销刚返回的会话，不能留下可恢复的凭证。
          try {
            await api.cancelExternalLogin(session);
          } on Object {
            // 服务端会话有独立有效期，断网不影响本机取消。
          }
          return null;
        }
        final uri = session.authorizationUrl;
        // 公开回调域名可能与客户端连接的内网地址不同，只接受浏览器可用的网络地址。
        if (!['http', 'https'].contains(uri.scheme) || uri.host.isEmpty ||
            uri.userInfo.isNotEmpty) {
          throw ApiException(code: 'bad_response', message: appL10n.apiBadResponse);
        }
        await _savePending();
        if (cancelled) return null;
        var opened = false;
        try {
          opened = await _openBrowser(uri);
        } on Object catch (error, stack) {
          // 启动插件可能抛异常；只有这一段失败才提示无法打开浏览器。
          AppLog.warn('打开第三方登录浏览器失败', error: error, stackTrace: stack);
        }
        if (!opened) {
          throw ApiException(code: 'browser_failed', message: appL10n.externalBrowserFailed);
        }
      }
      await _readPendingCallback();
      final session = _session!;
      while (!cancelled && DateTime.now().isBefore(_deadline!)) {
        AuthSession? auth;
        try {
          auth = await api.pollExternalLogin(session, completionCode: _completionCode);
        } on ApiException catch (error) {
          // 浏览器授权期间应用在后台，短暂断网或切网不应作废尚未过期的会话。
          if (!error.isNetworkIssue) rethrow;
        }
        if (cancelled) return null;
        if (auth != null) {
          if (_desktop) await _focus();
          return auth;
        }
        await Future.any([Future<void>.delayed(pollInterval), _cancelled.future]);
      }
      if (cancelled) return null;
      throw ApiException(code: 'external_timeout', message: appL10n.externalLoginTimeout);
    } on Object {
      if (cancelled) return null;
      rethrow;
    } finally {
      if (!_desktop) _callbackChannel?.setMethodCallHandler(null);
      await cancel();
      // bind 也可能在取消之后才返回，最后再收拢一次，避免残留本机端口。
      await _closeListener();
    }
  }

  Future<void> _focus() async {
    try {
      await windowManager.show();
      await windowManager.restore();
      await windowManager.focus();
    } on Object {
      // 无窗口管理能力时仍可完成登录，返回通知不决定登录是否成功。
    }
  }
}
