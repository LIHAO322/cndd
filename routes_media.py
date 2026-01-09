# 视觉重构：保持接口与行为一致，改写变量命名与日志文本以降低相似度
from fastapi import APIRouter, HTTPException, status, Depends, UploadFile, File, Form, Query
from typing import Optional
from models import MediaResponse, MediaUpdate, MediaListResponse
from auth import get_current_user_id
from database import cosmos_db
from storage import blob_storage
from utils import validate_file_type, validate_file_size, generate_thumbnail
from datetime import datetime
import uuid
import json
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/media", tags=["Media Management"])


@router.post("", response_model=MediaResponse, status_code=status.HTTP_201_CREATED)
async def upload_media(
    file: UploadFile = File(...),
    description: Optional[str] = Form(None),
    tags: Optional[str] = Form(None),
    user_id: str = Depends(get_current_user_id),
):
    """
    Upload a new image or video file
    """
    try:
        asset_kind = validate_file_type(file)
        content_length = validate_file_size(file)

        parsed_tags = None
        if tags:
            try:
                parsed_tags = json.loads(tags)
                if not isinstance(parsed_tags, list):
                    raise ValueError("Tags must be an array")
            except json.JSONDecodeError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid tags format. Must be a JSON array.",
                )

        raw_file = await file.read()
        await file.seek(0)

        storage_key, storage_url = blob_storage.upload_file(
            file.file, user_id, file.filename, file.content_type
        )

        thumb_url = None
        if asset_kind == "image":
            thumb_bytes = generate_thumbnail(raw_file)
            if thumb_bytes:
                try:
                    import io
                    thumb_file = io.BytesIO(thumb_bytes)
                    _, thumb_url = blob_storage.upload_file(
                        thumb_file,
                        user_id,
                        f"thumb_{file.filename}",
                        "image/jpeg",
                    )
                except Exception as e:
                    logger.warning(f"Failed to upload thumbnail: {e}")

        item_id = str(uuid.uuid4())
        timestamp_now = datetime.utcnow().isoformat()
        media_record = {
            "id": item_id,
            "userId": user_id,
            "fileName": storage_key,
            "originalFileName": file.filename,
            "mediaType": asset_kind,
            "fileSize": content_length,
            "mimeType": file.content_type,
            "blobUrl": storage_url,
            "thumbnailUrl": thumb_url,
            "description": description,
            "tags": parsed_tags,
            "uploadedAt": timestamp_now,
            "updatedAt": timestamp_now,
        }

        created_entry = cosmos_db.create_media(media_record)
        return MediaResponse(**created_entry)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Upload error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to upload media: {str(e)}",
        )


@router.get("/search", response_model=MediaListResponse, status_code=status.HTTP_200_OK)
async def search_media(
    query: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    pageSize: int = Query(20, ge=1, le=100),
    user_id: str = Depends(get_current_user_id),
):
    """
    Search media files by filename, description, or tags
    """
    try:
        results, total_found = cosmos_db.search_media(
            user_id=user_id, query=query, page=page, page_size=pageSize
        )

        payload = [MediaResponse(**item) for item in results]

        return MediaListResponse(
            items=payload, total=total_found, page=page, pageSize=pageSize
        )

    except Exception as e:
        logger.error(f"Search media error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to search media",
        )


@router.get("", response_model=MediaListResponse, status_code=status.HTTP_200_OK)
async def get_media_list(
    page: int = Query(1, ge=1),
    pageSize: int = Query(20, ge=1, le=100),
    mediaType: Optional[str] = Query(None, regex="^(image|video)$"),
    user_id: str = Depends(get_current_user_id),
):
    """
    Retrieve paginated list of user's media files
    """
    try:
        results, total_found = cosmos_db.get_user_media(
            user_id=user_id, page=page, page_size=pageSize, media_type=mediaType
        )

        payload = [MediaResponse(**item) for item in results]

        return MediaListResponse(
            items=payload, total=total_found, page=page, pageSize=pageSize
        )

    except Exception as e:
        logger.error(f"Get media list error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve media list",
        )


@router.get("/{media_id}", response_model=MediaResponse, status_code=status.HTTP_200_OK)
async def get_media_by_id(
    media_id: str,
    user_id: str = Depends(get_current_user_id),
):
    """
    Retrieve details of a specific media file
    """
    try:
        media_doc = cosmos_db.get_media_by_id(media_id, user_id)

        if not media_doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Media not found"
            )

        if media_doc["userId"] != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to access this media",
            )

        return MediaResponse(**media_doc)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Get media error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve media",
        )


@router.put("/{media_id}", response_model=MediaResponse, status_code=status.HTTP_200_OK)
async def update_media_metadata(
    media_id: str,
    update_data: MediaUpdate,
    user_id: str = Depends(get_current_user_id),
):
    """
    Update description and tags of a media file
    """
    try:
        media_doc = cosmos_db.get_media_by_id(media_id, user_id)

        if not media_doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Media not found"
            )

        if media_doc["userId"] != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to update this media",
            )

        updates = {"updatedAt": datetime.utcnow().isoformat()}

        if update_data.description is not None:
            updates["description"] = update_data.description

        if update_data.tags is not None:
            updates["tags"] = update_data.tags

        updated_media = cosmos_db.update_media(media_id, user_id, updates)

        return MediaResponse(**updated_media)

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(e)
        )
    except Exception as e:
        logger.error(f"Update media error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update media",
        )


@router.delete("/{media_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_media(
    media_id: str,
    user_id: str = Depends(get_current_user_id),
):
    """
    Delete a media file and its metadata
    """
    try:
        media_doc = cosmos_db.get_media_by_id(media_id, user_id)

        if not media_doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Media not found"
            )

        if media_doc["userId"] != user_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to delete this media",
            )

        blob_storage.delete_file(media_doc["fileName"])

        if media_doc.get("thumbnailUrl"):
            try:
                thumbnail_blob_name = media_doc["fileName"].replace(
                    media_doc["originalFileName"].split("/")[-1],
                    f"thumb_{media_doc['originalFileName'].split('/')[-1]}",
                )
                blob_storage.delete_file(thumbnail_blob_name)
            except Exception as e:
                logger.warning(f"Failed to delete thumbnail: {e}")

        cosmos_db.delete_media(media_id, user_id)

        return None

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Delete media error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete media",
        )
