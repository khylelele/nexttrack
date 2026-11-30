from rest_framework import serializers


class PreferencesSerializer(serializers.Serializer):
    discovery = serializers.FloatField(min_value=0, max_value=1, default=0.5)  # familiar (0) <-> new (1)
    diversity = serializers.FloatField(min_value=0, max_value=1, default=0.5)  # same artist (0) <-> mixed (1)
    tags = serializers.ListField(child=serializers.CharField(max_length=50), default=list, max_length=10)
    era = serializers.ListField(child=serializers.IntegerField(min_value=1900, max_value=2100),
                                required=False, min_length=2, max_length=2)

    def validate_era(self, value):
        if value[0] > value[1]:
            raise serializers.ValidationError("era must be [from_year, to_year] with from <= to.")
        return value


class NextTrackRequestSerializer(serializers.Serializer):
    tracks = serializers.ListField(child=serializers.CharField(max_length=64), min_length=1, max_length=20)
    preferences = PreferencesSerializer(required=False, default=dict)
    exclude = serializers.ListField(child=serializers.CharField(max_length=64), default=list, max_length=100)
