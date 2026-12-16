"""Fixed outbound text. Never format tool output, private titles or exceptions."""

from collections import Counter
from datetime import date
import json

_KEYS = (
    "inbox",
    "scheduled",
    "desk",
    "duplex",
    "paper",
    "shadow",
    "test",
    "completed",
    "failed",
    "interrupted",
    "partial",
    "review",
    "settled",
    "incident",
    "recovered",
    "action",
)
_COPY = {
    "en": "Research|Scheduled research|Desk|Background task|Paper|Shadow|Test message|Completed|Failed|Interrupted|Partially completed|Review needed|Settled|Settlement blocked|Settlement restored|Open the task inbox for details.",
    "zh-CN": "研究|定时研究|研究团队|后台任务|模拟账户|影子账户|测试消息|已完成|失败|已中断|部分完成|等待审批|已结算|结算受阻|结算已恢复|打开任务收件箱查看详情。",
    "ja": "調査|定期調査|Desk|バックグラウンドタスク|模擬口座|シャドー口座|テスト通知|完了|失敗|中断|一部完了|要確認|精算済み|精算停止|精算再開|詳細はタスクの受信箱で確認してください。",
    "ko": "리서치|예약 리서치|Desk|백그라운드 작업|모의 계좌|섀도 계좌|테스트 알림|완료|실패|중단|일부 완료|검토 필요|정산 완료|정산 지연|정산 복구|작업 수신함에서 확인하세요.",
    "ar": "بحث|بحث مجدول|Desk|مهمة في الخلفية|حساب تجريبي|حساب ظل|رسالة اختبار|اكتمل|فشل|توقف|اكتمل جزئيًا|مراجعة مطلوبة|تمت التسوية|تعذرت التسوية|استؤنفت التسوية|افتح صندوق المهام للتفاصيل.",
    "es": "Investigación|Investigación programada|Desk|Tarea en segundo plano|Cuenta simulada|Cuenta sombra|Mensaje de prueba|Completado|Falló|Interrumpido|Resultado parcial|Requiere revisión|Liquidación completada|Liquidación bloqueada|Liquidación restablecida|Consulta la bandeja de tareas.",
    "de": "Analyse|Geplante Analyse|Desk|Hintergrundaufgabe|Demokonto|Schattenkonto|Testnachricht|Abgeschlossen|Fehlgeschlagen|Unterbrochen|Teilweise abgeschlossen|Prüfung erforderlich|Abgerechnet|Abrechnung blockiert|Abrechnung wieder möglich|Details im Aufgabeneingang.",
    "pt-BR": "Pesquisa|Pesquisa agendada|Desk|Tarefa em segundo plano|Conta simulada|Conta sombra|Mensagem de teste|Concluído|Falhou|Interrompido|Resultado parcial|Revisão necessária|Liquidação concluída|Liquidação bloqueada|Liquidação retomada|Consulte a caixa de tarefas.",
    "id": "Riset|Riset terjadwal|Desk|Tugas latar belakang|Akun simulasi|Akun bayangan|Pesan uji|Selesai|Gagal|Terputus|Selesai sebagian|Perlu ditinjau|Penyelesaian selesai|Penyelesaian terhambat|Penyelesaian pulih|Lihat kotak masuk tugas.",
    "fa": "پژوهش|پژوهش زمان‌بندی‌شده|Desk|کار پس‌زمینه|حساب آزمایشی|حساب سایه|پیام آزمایشی|تکمیل شد|ناموفق|متوقف شد|تکمیل جزئی|نیاز به بررسی|تسویه شد|تسویه مسدود شد|تسویه از سر گرفته شد|صندوق کارها را بررسی کنید.",
    "tr": "Araştırma|Planlı araştırma|Araştırma masası|Arka plan görevi|Deneme hesabı|Gölge hesap|Test mesajı|Tamamlandı|Başarısız|Kesildi|Kısmen tamamlandı|İnceleme gerekli|Takas tamamlandı|Takas engellendi|Takas yeniden başladı|Ayrıntılar için görev kutusunu açın.",
}
LABELS = {lang: dict(zip(_KEYS, line.split("|"), strict=True)) for lang, line in _COPY.items()}


def render(rows, language):
    """Produce a short status or digest from validated event types.

    Args:
        rows: Frozen batch.
        language: UI locale at subscription.

    Returns:
        Plain text with a public lookup code for single events.
    """
    labels = LABELS[language]
    if rows[0]["source"] == "test":
        return "Vibe-Trading · " + labels["test"]
    counts = Counter((r["source"], r["kind"]) for r in rows)
    lines = ["Vibe-Trading"]
    for (source, kind), count in counts.items():
        lines.append(f"{labels[source]} · {labels[kind]}" + (f" × {count}" if len(rows) > 1 else ""))
    if len(rows) == 1:
        item = rows[0]
        day = json.loads(item["detail"]).get("day")
        if day:
            lines.append(date.fromisoformat(day).isoformat())
        lines.append("#" + item["event"][:8])
    return "\n".join([*lines, labels["action"]])
