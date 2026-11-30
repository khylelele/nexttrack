from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .lb_client import UpstreamError
from .serializers import NextTrackRequestSerializer
from .strategies import get_strategy


class NextTrackView(APIView):
    """POST /api/v1/next-track - stateless: nothing from the request is stored."""

    def post(self, request):
        ser = NextTrackRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        try:
            result = get_strategy().next_track(data['tracks'], data['preferences'], data['exclude'])
        except UpstreamError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        if result is None:
            return Response({'detail': 'No candidate tracks available.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(result)
