export type DesktopLocale = "en" | "zh-CN" | "ja" | "ko" | "ar";

export type DesktopMessages = {
  startupFailureTitle: string;
  backendAlreadyRunning: string;
  backendUnexpectedExit: string;
  backendStarting: string;
  backendReady: string;
  backendNotStarted: string;
  backendExitedEarly: string;
  backendHealthTimeout: string;
  backendNotFound: string;
  portUnavailable: string;
  credentialEncryptionUnavailable: string;
  credentialFileUnsupported: string;
  credentialKeyUnsupported: string;
  credentialRequestInvalid: string;
  credentialStoreUnavailable: string;
  closingService: string;
  devices: string;
  phone: string;
  phoneWarning: string;
  phoneNetwork: string;
  phoneHint: string;
  phoneConnected: string;
  phoneStop: string;
  localWorkspace: string;
  workspaceTitle: string;
  workspaceHint: string;
  workspaceConnect: string;
  workspaceInvalid: string;
  workspaceOffline: string;
  workspaceRetry: string;
  menuApplication: string;
  menuRestartService: string;
  menuOpenLogs: string;
  openWindow: string;
  cancel: string;
  proceed: string;
  busy: string;
  live: string;
  unknown: string;
  rendererFailed: string;
  diagnostics: string;
  menuBackground: string;
  backgroundDetail: string;
  menuQuit: string;
  menuView: string;
  menuReload: string;
  menuDeveloperTools: string;
  menuActualSize: string;
  menuZoomIn: string;
  menuZoomOut: string;
  menuFullscreen: string;
  loadingTitle: string;
  loadingMessage: string;
  loadingRetry: string;
  loadingOpenLogs: string;
  loadingFailedTitle: string;
  loadingRestartingTitle: string;
};

export type DesktopRendererLocale = {
  locale: DesktopLocale;
  direction: "ltr" | "rtl";
  messages: Pick<
    DesktopMessages,
    | "loadingTitle"
    | "loadingMessage"
    | "loadingRetry"
    | "loadingOpenLogs"
    | "loadingFailedTitle"
    | "loadingRestartingTitle"
  >;
};

const messages: Record<DesktopLocale, DesktopMessages> = {
  en: {
    startupFailureTitle: "Vibe-Trading Desktop failed to start",
    backendAlreadyRunning: "The backend process is already running.",
    backendUnexpectedExit: "The Vibe-Trading backend exited unexpectedly (code {code}).",
    backendStarting: "Backend started; waiting for health check · {port}",
    backendReady: "Local service is ready · {port}",
    backendNotStarted: "The backend has not started.",
    backendExitedEarly: "The Vibe-Trading backend exited before it was ready (code {code}).\n{details}",
    backendHealthTimeout: "Timed out waiting for the Vibe-Trading backend.\n{details}",
    backendNotFound: "Could not find vibe-trading.exe. Install the backend first or set VIBE_TRADING_EXECUTABLE.",
    portUnavailable: "Could not allocate a local port.",
    credentialEncryptionUnavailable: "Credential encryption is unavailable for this user session.",
    credentialFileUnsupported: "The desktop credential file format is not supported.",
    credentialKeyUnsupported: "This credential key is not supported.",
    credentialRequestInvalid: "The credential request is invalid.",
    credentialStoreUnavailable: "Secure credential storage has not been initialized.",
    closingService: "Closing the local service…",
    workspaceTitle: "Open shared workspace",
    devices: "Devices",
    phone: "Connect phone",
    phoneWarning: "Use a trusted private network. A paired phone has full access to this workspace, including trading controls. Close the pairing window to disconnect.",
    phoneNetwork: "Join the same private Wi-Fi network and try again.",
    phoneHint: "Scan within 3 minutes. Verify the certificate fingerprint below before entering the code. If you cannot verify it, stop.",
    phoneConnected: "Phone connected for up to 12 hours. Keep this window open.",
    phoneStop: "Stop sharing",
    localWorkspace: "Use local workspace",
    workspaceHint: "Enter your trusted HTTPS server. Desktop will reopen it next time without starting a local service. Sign in under Settings.",
    workspaceConnect: "Connect",
    workspaceInvalid: "Use an HTTPS address without a path or key. HTTP is for localhost only.",
    workspaceOffline: "Cannot reach this workspace",
    workspaceRetry: "Check your connection and the server, then try again.",
    menuApplication: "Application",
    menuRestartService: "Restart local service",
    menuOpenLogs: "Open log folder",
    openWindow: "Open window",
    cancel: "Cancel",
    proceed: "Continue",
    busy: "Local tasks or schedules may be interrupted. Continue?",
    live: "A live runner is active. Stopping it does not cancel broker orders. Continue?",
    unknown: "Task status is unavailable. Continuing may interrupt work.",
    rendererFailed: "The desktop interface failed to load.",
    diagnostics: "Save diagnostics",
    backgroundDetail: "Background tasks and paired phones stay connected. Close the sharing panel to disconnect the phone. Change this choice in the app menu.",
    menuBackground: "Keep running when window closes",
    menuQuit: "Quit",
    menuView: "View",
    menuReload: "Reload",
    menuDeveloperTools: "Developer tools",
    menuActualSize: "Actual size",
    menuZoomIn: "Zoom in",
    menuZoomOut: "Zoom out",
    menuFullscreen: "Fullscreen",
    loadingTitle: "Starting Vibe-Trading Desktop",
    loadingMessage: "The desktop app is preparing the local service. The first start may take a moment.",
    loadingRetry: "Retry",
    loadingOpenLogs: "Open log folder",
    loadingFailedTitle: "Startup failed",
    loadingRestartingTitle: "Restarting",
  },
  "zh-CN": {
    startupFailureTitle: "Vibe-Trading Desktop 启动失败",
    backendAlreadyRunning: "后端进程已经在运行。",
    backendUnexpectedExit: "Vibe-Trading 后端意外退出（代码 {code}）。",
    backendStarting: "后端已启动，正在等待健康检查 · {port}",
    backendReady: "本地服务已就绪 · {port}",
    backendNotStarted: "后端尚未启动。",
    backendExitedEarly: "Vibe-Trading 后端在就绪前退出（代码 {code}）。\n{details}",
    backendHealthTimeout: "等待 Vibe-Trading 后端就绪超时。\n{details}",
    backendNotFound: "找不到 vibe-trading.exe。请先安装后端，或设置 VIBE_TRADING_EXECUTABLE。",
    portUnavailable: "无法分配本地端口。",
    credentialEncryptionUnavailable: "当前用户会话无法使用凭据加密。",
    credentialFileUnsupported: "桌面凭据文件格式不受支持。",
    credentialKeyUnsupported: "不支持该凭据键。",
    credentialRequestInvalid: "凭据请求无效。",
    credentialStoreUnavailable: "安全凭据存储尚未初始化。",
    closingService: "正在关闭本地服务…",
    workspaceTitle: "打开共享工作区",
    devices: "设备",
    phone: "连接手机",
    phoneWarning: "仅在可信的私人网络上使用。配对手机可完整访问本机工作区，包括交易控制。关闭配对窗口即断开。",
    phoneNetwork: "请在同一个私人 Wi-Fi 网络下重试。",
    phoneHint: "请在 3 分钟内扫码。输入配对码前，先核对下方证书指纹。无法核对时请停止。",
    phoneConnected: "手机已连接，最长 12 小时。请保留此窗口。",
    phoneStop: "停止共享",
    localWorkspace: "使用本机工作区",
    workspaceHint: "输入可信的 HTTPS 服务地址，连接后在设置中登录。下次打开将直接连接此工作区，不启动本机服务。",
    workspaceConnect: "连接",
    workspaceInvalid: "请输入不含路径和密钥的 HTTPS 地址。仅本机可用 HTTP。",
    workspaceOffline: "无法连接到工作区",
    workspaceRetry: "请检查网络和服务器后重试。",
    menuApplication: "应用",
    menuRestartService: "重启本地服务",
    menuOpenLogs: "打开日志文件夹",
    openWindow: "打开窗口",
    cancel: "取消",
    proceed: "继续",
    busy: "继续操作可能中断本地任务或定时研究，是否继续？",
    live: "实盘正在运行。停止本地服务不会撤销券商订单，是否继续？",
    unknown: "无法确认任务状态，继续操作可能中断任务。",
    rendererFailed: "桌面界面加载失败。",
    diagnostics: "保存诊断信息",
    backgroundDetail: "后台任务会继续运行，已配对的手机保持连接。关闭共享窗口可断开手机。可在应用菜单中更改此选择。",
    menuBackground: "关闭窗口时继续运行",
    menuQuit: "退出",
    menuView: "视图",
    menuReload: "刷新",
    menuDeveloperTools: "开发者工具",
    menuActualSize: "实际大小",
    menuZoomIn: "放大",
    menuZoomOut: "缩小",
    menuFullscreen: "全屏",
    loadingTitle: "正在启动 Vibe-Trading Desktop",
    loadingMessage: "桌面端正在准备本地服务，第一次启动可能需要一点时间。",
    loadingRetry: "重试",
    loadingOpenLogs: "打开日志文件夹",
    loadingFailedTitle: "启动失败",
    loadingRestartingTitle: "正在重新启动",
  },
  ja: {
    startupFailureTitle: "Vibe-Trading Desktop の起動に失敗しました",
    backendAlreadyRunning: "バックエンドプロセスはすでに実行中です。",
    backendUnexpectedExit: "Vibe-Trading バックエンドが予期せず終了しました（コード {code}）。",
    backendStarting: "バックエンドを起動しました。ヘルスチェックを待っています · {port}",
    backendReady: "ローカルサービスの準備ができました · {port}",
    backendNotStarted: "バックエンドはまだ起動していません。",
    backendExitedEarly: "Vibe-Trading バックエンドが準備完了前に終了しました（コード {code}）。\n{details}",
    backendHealthTimeout: "Vibe-Trading バックエンドの準備待ちがタイムアウトしました。\n{details}",
    backendNotFound: "vibe-trading.exe が見つかりません。バックエンドをインストールするか、VIBE_TRADING_EXECUTABLE を設定してください。",
    portUnavailable: "ローカルポートを割り当てられませんでした。",
    credentialEncryptionUnavailable: "このユーザーセッションでは資格情報の暗号化を利用できません。",
    credentialFileUnsupported: "デスクトップ資格情報ファイルの形式はサポートされていません。",
    credentialKeyUnsupported: "この資格情報キーはサポートされていません。",
    credentialRequestInvalid: "資格情報の要求が無効です。",
    credentialStoreUnavailable: "安全な資格情報ストアが初期化されていません。",
    closingService: "ローカルサービスを終了しています…",
    workspaceTitle: "共有ワークスペースを開く",
    devices: "デバイス",
    phone: "スマホを接続",
    phoneWarning: "信頼できるネットワークでのみ使用してください。スマホは取引操作を含む全機能にアクセスできます。この画面を閉じると切断します。",
    phoneNetwork: "同じプライベート Wi-Fi に接続してください。",
    phoneHint: "3 分以内にスキャンし、コード入力前に証明書の指紋を確認してください。確認できない場合は中止してください。",
    phoneConnected: "接続済み。最長 12 時間、この画面を開いたままにしてください。",
    phoneStop: "共有を停止",
    localWorkspace: "ローカルに切り替え",
    workspaceHint: "信頼できる HTTPS サーバーを入力し、設定でログインしてください。次回はローカルサービスを起動せずに接続します。",
    workspaceConnect: "接続",
    workspaceInvalid: "パスやキーのない HTTPS アドレスを入力してください。HTTP はローカルのみです。",
    workspaceOffline: "接続できません",
    workspaceRetry: "ネットワークとサーバーを確認し、再試行してください。",
    menuApplication: "アプリケーション",
    menuRestartService: "ローカルサービスを再起動",
    menuOpenLogs: "ログフォルダーを開く",
    openWindow: "ウィンドウを開く",
    cancel: "キャンセル",
    proceed: "続行",
    busy: "ローカルタスクや予約が中断される可能性があります。続行しますか？",
    live: "実取引が実行中です。停止しても証券会社の注文は取り消されません。続行しますか？",
    unknown: "タスクの状態を確認できません。作業が中断される可能性があります。",
    rendererFailed: "画面を読み込めませんでした。",
    diagnostics: "診断情報を保存",
    backgroundDetail: "バックグラウンドのタスクとペアリングしたスマホの接続を維持します。共有画面を閉じると切断します。設定はアプリメニューで変更できます。",
    menuBackground: "閉じるときに実行を続ける",
    menuQuit: "終了",
    menuView: "表示",
    menuReload: "再読み込み",
    menuDeveloperTools: "開発者ツール",
    menuActualSize: "実際のサイズ",
    menuZoomIn: "拡大",
    menuZoomOut: "縮小",
    menuFullscreen: "全画面表示",
    loadingTitle: "Vibe-Trading Desktop を起動しています",
    loadingMessage: "ローカルサービスを準備しています。初回起動には少し時間がかかる場合があります。",
    loadingRetry: "再試行",
    loadingOpenLogs: "ログフォルダーを開く",
    loadingFailedTitle: "起動に失敗しました",
    loadingRestartingTitle: "再起動しています",
  },
  ko: {
    startupFailureTitle: "Vibe-Trading Desktop를 시작하지 못했습니다",
    backendAlreadyRunning: "백엔드 프로세스가 이미 실행 중입니다.",
    backendUnexpectedExit: "Vibe-Trading 백엔드가 예기치 않게 종료되었습니다(코드 {code}).",
    backendStarting: "백엔드가 시작되었습니다. 상태 확인을 기다리는 중 · {port}",
    backendReady: "로컬 서비스가 준비되었습니다 · {port}",
    backendNotStarted: "백엔드가 아직 시작되지 않았습니다.",
    backendExitedEarly: "Vibe-Trading 백엔드가 준비되기 전에 종료되었습니다(코드 {code}).\n{details}",
    backendHealthTimeout: "Vibe-Trading 백엔드 준비를 기다리는 동안 시간이 초과되었습니다.\n{details}",
    backendNotFound: "vibe-trading.exe를 찾을 수 없습니다. 백엔드를 설치하거나 VIBE_TRADING_EXECUTABLE을 설정하세요.",
    portUnavailable: "로컬 포트를 할당할 수 없습니다.",
    credentialEncryptionUnavailable: "현재 사용자 세션에서 자격 증명 암호화를 사용할 수 없습니다.",
    credentialFileUnsupported: "데스크톱 자격 증명 파일 형식이 지원되지 않습니다.",
    credentialKeyUnsupported: "지원되지 않는 자격 증명 키입니다.",
    credentialRequestInvalid: "자격 증명 요청이 올바르지 않습니다.",
    credentialStoreUnavailable: "보안 자격 증명 저장소가 초기화되지 않았습니다.",
    closingService: "로컬 서비스를 종료하는 중…",
    workspaceTitle: "공유 작업 공간 열기",
    devices: "기기",
    phone: "휴대폰 연결",
    phoneWarning: "신뢰하는 사설망에서만 사용하세요. 휴대폰은 거래를 포함한 모든 기능을 사용할 수 있습니다. 창을 닫으면 연결이 끊깁니다.",
    phoneNetwork: "같은 사설 Wi-Fi에 연결하고 다시 시도하세요.",
    phoneHint: "3분 이내에 스캔하세요. 코드 입력 전 인증서 지문을 확인하세요. 확인할 수 없으면 중단하세요.",
    phoneConnected: "최대 12시간 연결됩니다. 창을 열어 두세요.",
    phoneStop: "공유 중지",
    localWorkspace: "로컬 작업 공간 사용",
    workspaceHint: "신뢰할 수 있는 HTTPS 주소를 입력하고 설정에서 로그인하세요. 다음에는 로컬 서비스를 시작하지 않고 바로 연결합니다.",
    workspaceConnect: "연결",
    workspaceInvalid: "경로와 키가 없는 HTTPS 주소를 입력하세요. HTTP는 로컬에서만 허용됩니다.",
    workspaceOffline: "작업 공간에 연결할 수 없습니다",
    workspaceRetry: "네트워크와 서버를 확인한 후 다시 시도하세요.",
    menuApplication: "애플리케이션",
    menuRestartService: "로컬 서비스 다시 시작",
    menuOpenLogs: "로그 폴더 열기",
    openWindow: "창 열기",
    cancel: "취소",
    proceed: "계속",
    busy: "로컬 작업이나 예약이 중단될 수 있습니다. 계속할까요?",
    live: "실거래 중입니다. 중지해도 증권사 주문은 취소되지 않습니다. 계속할까요?",
    unknown: "작업 상태를 확인할 수 없습니다. 작업이 중단될 수 있습니다.",
    rendererFailed: "화면을 불러오지 못했습니다.",
    diagnostics: "진단 저장",
    backgroundDetail: "백그라운드 작업과 페어링된 휴대폰 연결이 유지됩니다. 공유 창을 닫으면 연결이 해제됩니다. 앱 메뉴에서 변경할 수 있습니다.",
    menuBackground: "창을 닫으면 계속 실행",
    menuQuit: "종료",
    menuView: "보기",
    menuReload: "새로 고침",
    menuDeveloperTools: "개발자 도구",
    menuActualSize: "실제 크기",
    menuZoomIn: "확대",
    menuZoomOut: "축소",
    menuFullscreen: "전체 화면",
    loadingTitle: "Vibe-Trading Desktop 시작 중",
    loadingMessage: "로컬 서비스를 준비하고 있습니다. 처음 시작할 때는 잠시 시간이 걸릴 수 있습니다.",
    loadingRetry: "다시 시도",
    loadingOpenLogs: "로그 폴더 열기",
    loadingFailedTitle: "시작 실패",
    loadingRestartingTitle: "다시 시작하는 중",
  },
  ar: {
    startupFailureTitle: "تعذّر بدء Vibe-Trading Desktop",
    backendAlreadyRunning: "عملية الواجهة الخلفية قيد التشغيل بالفعل.",
    backendUnexpectedExit: "توقفت الواجهة الخلفية لـ Vibe-Trading بشكل غير متوقع (الرمز {code}).",
    backendStarting: "بدأت الواجهة الخلفية؛ جارٍ انتظار فحص السلامة · {port}",
    backendReady: "الخدمة المحلية جاهزة · {port}",
    backendNotStarted: "لم تبدأ الواجهة الخلفية بعد.",
    backendExitedEarly: "توقفت الواجهة الخلفية لـ Vibe-Trading قبل أن تصبح جاهزة (الرمز {code}).\n{details}",
    backendHealthTimeout: "انتهت مهلة انتظار جاهزية الواجهة الخلفية لـ Vibe-Trading.\n{details}",
    backendNotFound: "تعذّر العثور على vibe-trading.exe. ثبّت الواجهة الخلفية أولاً أو اضبط VIBE_TRADING_EXECUTABLE.",
    portUnavailable: "تعذّر تخصيص منفذ محلي.",
    credentialEncryptionUnavailable: "تشفير بيانات الاعتماد غير متاح لجلسة المستخدم الحالية.",
    credentialFileUnsupported: "تنسيق ملف بيانات اعتماد سطح المكتب غير مدعوم.",
    credentialKeyUnsupported: "مفتاح بيانات الاعتماد هذا غير مدعوم.",
    credentialRequestInvalid: "طلب بيانات الاعتماد غير صالح.",
    credentialStoreUnavailable: "لم تتم تهيئة مخزن بيانات الاعتماد الآمن.",
    closingService: "جارٍ إغلاق الخدمة المحلية…",
    workspaceTitle: "فتح مساحة عمل مشتركة",
    devices: "الأجهزة",
    phone: "ربط الهاتف",
    phoneWarning: "استخدم شبكة خاصة موثوقة. للهاتف وصول كامل بما فيه التداول. أغلق النافذة لقطع الاتصال.",
    phoneNetwork: "اتصل بشبكة واي فاي خاصة واحدة وحاول مجددا.",
    phoneHint: "امسح خلال 3 دقائق وتحقق من بصمة الشهادة أدناه قبل إدخال الرمز. توقف إذا تعذر التحقق.",
    phoneConnected: "تم الاتصال لمدة تصل إلى 12 ساعة. اترك النافذة مفتوحة.",
    phoneStop: "إيقاف المشاركة",
    localWorkspace: "استخدام مساحة العمل المحلية",
    workspaceHint: "أدخل عنوان HTTPS موثوقًا وسجّل الدخول من الإعدادات. سيتصل التطبيق به في المرة القادمة دون تشغيل خدمة محلية.",
    workspaceConnect: "اتصال",
    workspaceInvalid: "استخدم عنوان HTTPS بلا مسار أو مفتاح. يُسمح بـ HTTP محليًا فقط.",
    workspaceOffline: "تعذر الاتصال بمساحة العمل",
    workspaceRetry: "تحقق من الاتصال والخادم ثم أعد المحاولة.",
    menuApplication: "التطبيق",
    menuRestartService: "إعادة تشغيل الخدمة المحلية",
    menuOpenLogs: "فتح مجلد السجلات",
    openWindow: "فتح النافذة",
    cancel: "إلغاء",
    proceed: "متابعة",
    busy: "قد تتوقف المهام المحلية أو المجدولة. هل تريد المتابعة؟",
    live: "التداول الفعلي نشط. إيقافه لا يلغي أوامر الوسيط. هل تريد المتابعة؟",
    unknown: "تعذر التحقق من حالة المهام. قد تؤدي المتابعة إلى مقاطعتها.",
    rendererFailed: "تعذر تحميل الواجهة.",
    diagnostics: "حفظ التشخيص",
    backgroundDetail: "تستمر المهام في الخلفية وتبقى الهواتف المقترنة متصلة. أغلق نافذة المشاركة لقطع الاتصال. يمكنك تغيير هذا الخيار من قائمة التطبيق.",
    menuBackground: "متابعة التشغيل عند إغلاق النافذة",
    menuQuit: "إنهاء",
    menuView: "عرض",
    menuReload: "إعادة تحميل",
    menuDeveloperTools: "أدوات المطور",
    menuActualSize: "الحجم الفعلي",
    menuZoomIn: "تكبير",
    menuZoomOut: "تصغير",
    menuFullscreen: "ملء الشاشة",
    loadingTitle: "جارٍ بدء Vibe-Trading Desktop",
    loadingMessage: "يُجهّز تطبيق سطح المكتب الخدمة المحلية. قد يستغرق التشغيل الأول بعض الوقت.",
    loadingRetry: "إعادة المحاولة",
    loadingOpenLogs: "فتح مجلد السجلات",
    loadingFailedTitle: "فشل بدء التشغيل",
    loadingRestartingTitle: "جارٍ إعادة التشغيل",
  },
};

export function resolveDesktopLocale(rawLocale: string | undefined): DesktopLocale {
  const normalized = (rawLocale ?? "").trim().toLowerCase().replaceAll("_", "-");
  if (normalized === "zh" || normalized.startsWith("zh-cn") || normalized.startsWith("zh-hans")) {
    return "zh-CN";
  }
  if (normalized === "ja" || normalized.startsWith("ja-")) return "ja";
  if (normalized === "ko" || normalized.startsWith("ko-")) return "ko";
  if (normalized === "ar" || normalized.startsWith("ar-")) return "ar";
  return "en";
}

export function getDesktopMessages(locale: DesktopLocale): DesktopMessages {
  return messages[locale];
}

export function getRendererLocale(locale: DesktopLocale): DesktopRendererLocale {
  const localeMessages = getDesktopMessages(locale);
  return {
    locale,
    direction: locale === "ar" ? "rtl" : "ltr",
    messages: {
      loadingTitle: localeMessages.loadingTitle,
      loadingMessage: localeMessages.loadingMessage,
      loadingRetry: localeMessages.loadingRetry,
      loadingOpenLogs: localeMessages.loadingOpenLogs,
      loadingFailedTitle: localeMessages.loadingFailedTitle,
      loadingRestartingTitle: localeMessages.loadingRestartingTitle,
    },
  };
}

export function formatDesktopMessage(
  template: string,
  values: Record<string, string | number | null | undefined>,
): string {
  return template.replace(/\{([a-zA-Z0-9_]+)\}/gu, (_match, key: string) => {
    const value = values[key];
    return value === null || value === undefined ? "" : String(value);
  });
}
