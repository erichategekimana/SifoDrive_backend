from rest_framework import serializers

from apps.core.validators import validate_document_or_image_upload, validate_safe_http_url
from apps.live_classes.models import ClassResource


class ClassResourceSerializer(serializers.ModelSerializer):
    """Serializer for supplementary study materials attached to a class."""
    uploaded_by_name = serializers.CharField(source="uploaded_by.get_full_name", read_only=True)

    class Meta:
        model = ClassResource
        fields = [
            "id",
            "live_class",
            "title",
            "file",
            "external_link",
            "description",
            "uploaded_by",
            "uploaded_by_name",
            "created_at",
        ]
        read_only_fields = ["id", "uploaded_by", "uploaded_by_name", "created_at"]


class ClassResourceCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ClassResource
        fields = [
            "title",
            "file",
            "external_link",
            "description",
        ]

    def validate_file(self, file_obj):
        return validate_document_or_image_upload(file_obj, max_size_mb=15)

    def validate_external_link(self, value):
        return validate_safe_http_url(value)

    def validate(self, attrs):
        if not attrs.get("file") and not attrs.get("external_link"):
            raise serializers.ValidationError("Either an uploaded file or an external link must be provided.")
        return attrs
