"""The one endpoint the microphone buttons call (rules in core/voice.py)."""
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from . import voice


@require_POST
def voice_transcribe(request):
    f = request.FILES.get("audio")
    if f is None:
        return JsonResponse({"ok": False, "error": "No recording came through."}, status=400)
    try:
        text = voice.transcribe(request.user, f.read(voice.MAX_BYTES + 1), f.name or "clip.webm", f.content_type or "", request.POST.get("context", ""))
    except voice.VoiceError as exc:
        return JsonResponse({"ok": False, "error": str(exc), "retry": exc.retry}, status=503 if exc.retry else 400)
    return JsonResponse({"ok": True, "text": text})
