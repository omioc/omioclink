import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:omioclink_client/data/api_client.dart';
import 'package:omioclink_client/data/external_login.dart';
import 'package:omioclink_client/data/models.dart';
import 'package:omioclink_client/data/server_endpoint.dart';
import 'package:omioclink_client/l10n/generated/app_l10n.dart';

const endpoint = ServerEndpoint(host: 'localhost', port: 21077);
const auth = {
  'accessToken': 'application-token', 'expiresIn': 100,
  'user': {'id': 1, 'username': 'ext_user', 'displayName': 'External', 'passwordLogin': false},
};

http.Response jsonResponse(Object? body) => http.Response(jsonEncode(body), 200,
  headers: {'content-type': 'application/json'});

class _LoopbackHttpOverrides extends HttpOverrides {}

const androidChannel = MethodChannel('omioclink/external_login');
const flowId = 'local-session-identifier';
const flowSecret = 'client-session-secret-for-restoration';
final completionCode = 'c' * 32;

Future<File> temporaryPendingFile() async {
  final directory = await Directory.systemTemp.createTemp('omioclink-external-login-');
  final file = File('${directory.path}/pending.json');
  addTearDown(() async {
    if (await file.exists()) await file.delete();
    await directory.delete();
  });
  return file;
}

Map<String, Object> pendingSession({DateTime? deadline, String? server}) => {
  'endpoint': server ?? endpoint.toString(), 'id': flowId, 'secret': flowSecret,
  'authorizationUrl': 'http://localhost:21077/browser', 'expiresIn': 300,
  'expiresAt': (deadline ?? DateTime.now().add(const Duration(minutes: 4))).millisecondsSinceEpoch,
};

Future<void> nativeCallback(String session, String completion) async {
  await TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.handlePlatformMessage(
    androidChannel.name,
    const StandardMethodCodec().encodeMethodCall(MethodCall('callback',
      'omioclink://oauth/complete?session=$session&completion=$completion')),
    null,
  );
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('第三方登录的生成文案四语齐全且不以句号结尾', () async {
    final completed = <String>{};
    for (final locale in ['zh', 'en', 'ja', 'ko']) {
      final l10n = await AppL10n.delegate.load(Locale(locale));
      final texts = [l10n.externalLoginTitle, l10n.externalLoginWaiting,
        l10n.externalLoginCancel, l10n.externalBrowserFailed, l10n.externalLoginFailed,
        l10n.externalLoginTimeout, l10n.externalLoginComplete, l10n.externalReturnInvalid];
      for (final text in texts) {
        expect(text.trim(), isNotEmpty);
        expect(text, isNot(endsWith('.')));
        expect(text, isNot(contains('。')));
      }
      completed.add(l10n.externalLoginComplete);
    }
    expect(completed.length, 4);
    final english = await AppL10n.delegate.load(const Locale('en'));
    expect(english.externalLoginTitle, 'Third-party sign-in');
  });

  test('发现身份源兼容旧服务器，第三方用户保留账号类型', () {
    final legacy = ServerDescriptor.fromJson({'name': 'old', 'version': 'old'});
    expect(legacy.externalProviders, isEmpty);
    final info = ServerDescriptor.fromJson({
      'name': 'server', 'version': 'test',
      'externalProviders': [{'id': 'p', 'name': 'Provider', 'iconUrl': 'https://issuer/icon.png'}],
    });
    expect(info.externalProviders.single.name, 'Provider');
    expect(User.fromJson(auth['user']! as Map<String, Object>).copyWith(displayName: 'New').passwordLogin, isFalse);
  });

  test('登录凭证通过 POST 领取，不出现在浏览器 URL 中', () async {
    final requests = <http.Request>[];
    late Uri returnUri;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      requests.add(request);
      if (request.url.path.endsWith('/start')) {
        returnUri = Uri.parse(jsonDecode(request.body)['returnUri'] as String);
        expect(returnUri.host, '127.0.0.1');
        return jsonResponse({'id': 'flow', 'secret': 'client-only-secret',
          'authorizationUrl': 'http://localhost:21077/api/v1/auth/external/browser/flow?ticket=ticket',
          'expiresIn': 60});
      }
      if (request.url.path.endsWith('/poll')) {
        expect(jsonDecode(request.body)['completionCode'], 'c' * 32);
        return jsonResponse(auth);
      }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    Uri? browser;
    final flow = ExternalLoginFlow(api: api, desktop: true,
      openBrowser: (uri) async {
        browser = uri;
        final callback = returnUri.replace(queryParameters: {'session': 'flow', 'completion': 'c' * 32});
        // 204：浏览器不离开管理页，凭证只在后台交给客户端
        expect((await HttpOverrides.runWithHttpOverrides(
          () => http.get(callback), _LoopbackHttpOverrides())).statusCode, 204);
        return true;
      });
    final result = await flow.run('provider');
    expect(result!.user.passwordLogin, isFalse);
    expect(browser.toString(), isNot(contains('client-only-secret')));
    expect(requests[1].method, 'POST');
    expect(requests[1].url.query, isEmpty);
    expect(jsonDecode(requests[1].body)['secret'], 'client-only-secret');
  });

  test('取消后不应用已经在途的登录结果，并撤销服务端会话', () async {
    final pending = Completer<http.Response>();
    final polled = Completer<void>();
    var revoked = false;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) { return jsonResponse({
        'id': 'flow', 'secret': 'secret', 'expiresIn': 60,
        'authorizationUrl': 'http://localhost:21077/browser',
      }); }
      if (request.url.path.endsWith('/poll')) { polled.complete(); return pending.future; }
      revoked = true;
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false, openBrowser: (_) async => true);
    final result = flow.run('provider');
    await polled.future;
    await flow.cancel();
    pending.complete(jsonResponse(auth));
    expect(await result, isNull);
    expect(revoked, isTrue);
  });

  test('拒绝服务端返回的非 HTTP(S) 启动地址', () async {
    var opened = false;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) { return jsonResponse({
        'id': 'flow', 'secret': 'secret', 'expiresIn': 60,
        'authorizationUrl': 'file:///unexpected',
      }); }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false,
      openBrowser: (_) async { opened = true; return true; });
    await expectLater(flow.run('provider'), throwsA(isA<ApiException>()));
    expect(opened, isFalse);
  });

  test('无法启动浏览器和授权超时都会释放会话', () async {
    var revokes = 0;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) { return jsonResponse({
        'id': 'flow', 'secret': 'secret', 'expiresIn': 0,
        'authorizationUrl': 'http://localhost:21077/browser',
      }); }
      revokes++;
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    for (final canOpen in [false, true]) {
      final flow = ExternalLoginFlow(api: api, desktop: false, openBrowser: (_) async => canOpen);
      await expectLater(flow.run('provider'), throwsA(isA<ApiException>()));
    }
    expect(revokes, 2);
  });

  test('浏览器插件抛出异常时仍使用浏览器启动失败提示', () async {
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) return jsonResponse(pendingSession());
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false,
      openBrowser: (_) async => throw PlatformException(code: 'launch_failed'));
    await expectLater(flow.run('provider'), throwsA(isA<ApiException>()
      .having((error) => error.code, 'code', 'browser_failed')));
  });

  test('Android 打开浏览器前保存会话，并接收尚未就绪时暂存的回调', () async {
    final file = await temporaryPendingFile();
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(androidChannel, (call) async {
      expect(call.method, 'takeCallback');
      return 'omioclink://oauth/complete?session=$flowId&completion=$completionCode';
    });
    addTearDown(() => messenger.setMockMethodCallHandler(androidChannel, null));
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) return jsonResponse(pendingSession());
      if (request.url.path.endsWith('/poll')) {
        expect(jsonDecode(request.body)['completionCode'], completionCode);
        return jsonResponse(auth);
      }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false, pendingPath: file.path,
      callbackChannel: androidChannel, openBrowser: (_) async {
        final saved = jsonDecode(await file.readAsString());
        expect(saved['secret'], flowSecret);
        expect(saved['endpoint'], endpoint.toString());
        expect(saved['providerId'], 'provider');
        expect(saved['completion'], isNull);
        return true;
      });
    expect((await flow.run('provider'))!.accessToken, 'application-token');
    expect(await file.exists(), isFalse);
  });

  test('进程重建后恢复原会话与初始回调，不重新发起授权', () async {
    final file = await temporaryPendingFile();
    await file.writeAsString(jsonEncode({...pendingSession(), 'providerId': 'provider'}));
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(androidChannel, (_) async =>
      'omioclink://oauth/complete?session=$flowId&completion=$completionCode');
    addTearDown(() => messenger.setMockMethodCallHandler(androidChannel, null));
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      expect(request.url.path.endsWith('/start'), isFalse);
      if (request.url.path.endsWith('/poll')) {
        final body = jsonDecode(request.body);
        expect(body['secret'], flowSecret);
        expect(body['completionCode'], completionCode);
        return jsonResponse(auth);
      }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final restored = await ExternalLoginFlow.restore(api: api, pendingPath: file.path,
      callbackChannel: androidChannel);
    expect(restored, isNotNull);
    expect(restored!.providerId, 'provider');
    expect((await restored.resume())!.user.passwordLogin, isFalse);
    expect(await file.exists(), isFalse);
  });

  test('已保存的完成凭证支持继续领取，短暂切网不会作废会话', () async {
    final file = await temporaryPendingFile();
    await file.writeAsString(jsonEncode({...pendingSession(), 'completion': completionCode}));
    var polls = 0;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/poll')) {
        expect(jsonDecode(request.body)['completionCode'], completionCode);
        if (++polls == 1) throw const SocketException('network changed');
        return jsonResponse(auth);
      }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final restored = await ExternalLoginFlow.restore(api: api, pendingPath: file.path);
    expect((await restored!.resume())!.accessToken, 'application-token');
    expect(polls, 2);
    expect(await file.exists(), isFalse);
  });

  test('回调仍校验原会话，错误回调不能替换保存的凭证', () async {
    final file = await temporaryPendingFile();
    var polls = 0;
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(androidChannel, (_) async =>
      'omioclink://oauth/complete?session=other-session&completion=$completionCode');
    addTearDown(() => messenger.setMockMethodCallHandler(androidChannel, null));
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) return jsonResponse(pendingSession());
      if (request.url.path.endsWith('/poll')) {
        final body = jsonDecode(request.body);
        if (++polls == 1) {
          expect(body.containsKey('completionCode'), isFalse);
          await nativeCallback('other-session', 'w' * 32);
          expect(jsonDecode(await file.readAsString())['completion'], isNull);
          await nativeCallback(flowId, completionCode);
          return jsonResponse(null);
        }
        expect(body['completionCode'], completionCode);
        return jsonResponse(auth);
      }
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false, pendingPath: file.path,
      callbackChannel: androidChannel, pollInterval: Duration.zero, openBrowser: (_) async => true);
    expect((await flow.run('provider'))!.accessToken, 'application-token');
    expect(polls, 2);
  });

  for (final invalid in ['expired', 'other-server', 'corrupted', 'invalid-secret']) {
    test('不恢复 $invalid 授权状态并清理暂存文件', () async {
      final file = await temporaryPendingFile();
      final data = pendingSession(
        deadline: invalid == 'expired' ? DateTime.now().subtract(const Duration(seconds: 1)) : null,
        server: invalid == 'other-server' ? 'https://other-server' : null,
      );
      if (invalid == 'invalid-secret') data['secret'] = 'short';
      await file.writeAsString(invalid == 'corrupted' ? '{broken' : jsonEncode(data));
      final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
        fail('无效状态不应发起网络请求');
      }));
      addTearDown(api.close);
      expect(await ExternalLoginFlow.restore(api: api, pendingPath: file.path), isNull);
      expect(await file.exists(), isFalse);
    });
  }

  test('取消恢复的会话会删除凭证，并且只撤销一次', () async {
    final file = await temporaryPendingFile();
    await file.writeAsString(jsonEncode(pendingSession()));
    var revoked = 0;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      expect(request.url.path.endsWith('/cancel'), isTrue);
      revoked++;
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final restored = await ExternalLoginFlow.restore(api: api, pendingPath: file.path);
    await restored!.cancel();
    await restored.cancel();
    expect(await file.exists(), isFalse);
    expect(revoked, 1);
  });

  test('start 返回前取消也会撤销稍后到达的会话', () async {
    final started = Completer<void>();
    final pending = Completer<http.Response>();
    var revoked = 0;
    final api = ApiClient(endpoint: endpoint, httpClient: MockClient((request) async {
      if (request.url.path.endsWith('/start')) {
        started.complete();
        return pending.future;
      }
      expect(request.url.path.endsWith('/cancel'), isTrue);
      revoked++;
      return http.Response('', 204);
    }));
    addTearDown(api.close);
    final flow = ExternalLoginFlow(api: api, desktop: false,
      openBrowser: (_) async { fail('已取消时不能打开浏览器'); });
    final result = flow.run('provider');
    await started.future;
    await flow.cancel();
    pending.complete(jsonResponse(pendingSession()));
    expect(await result, isNull);
    expect(revoked, 1);
  });
}
