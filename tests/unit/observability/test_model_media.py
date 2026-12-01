from swe.observability.model_io import _copy
from swe.observability.model_media import contains_media_reference


class Reservation:
    def grow(self, size):
        return True


def test_media_snapshot_keeps_positions_and_discards_inline_data():
    source = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "url", "url": "file:///workspace/media/a.png"},
                },
                {"type": "audio", "source": {"type": "base64", "data": "secret"}},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,secret"},
                },
            ],
        },
    ]
    result = _copy(source, Reservation())
    blocks = result[0]["content"]
    assert blocks == [
        {"type": "image", "media_reference": "/workspace/media/a.png"},
        {"type": "audio", "media_reference": None},
        {"type": "image", "media_reference": None},
    ]
    assert "secret" not in str(result)
    assert contains_media_reference(result, "/workspace/media/a.png")
    assert not contains_media_reference(result, "/workspace/media/b.png")
