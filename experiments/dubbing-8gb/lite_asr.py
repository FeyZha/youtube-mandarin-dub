"""Use a single decoding pass for original words on the CPU."""
import sys


if __name__ == '__main__':
    sys.path.insert(0, sys.argv.pop(2))
    import faster_whisper
    from speech_words import worker

    class StreamingRecognizer(faster_whisper.WhisperModel):
        def transcribe(self, audio, **options):
            if options.get('language') == 'en':
                options.update(temperature=0., beam_size=2)
            return super().transcribe(audio, **options)

    faster_whisper.WhisperModel = StreamingRecognizer
    worker()
