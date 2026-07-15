from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=255,
        help_text='Start location within the USA, e.g. "New York, NY".',
    )
    finish = serializers.CharField(
        max_length=255,
        help_text='Finish location within the USA, e.g. "Los Angeles, CA".',
    )

    def validate_start(self, value: str) -> str:
        return value.strip()

    def validate_finish(self, value: str) -> str:
        return value.strip()
