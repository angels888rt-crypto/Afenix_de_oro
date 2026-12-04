"""Dish API routers."""
import uuid
from fastapi import APIRouter, Depends, status, Query, File, UploadFile, HTTPException

from app.infrastructure.database.repositories import DishRepository, DishSubcategoryRepository
from app.application.use_cases.dish_use_cases import (
    CreateDishUseCase, GetDishUseCase, ListDishesUseCase, UpdateDishUseCase,
    DeleteDishUseCase, GetDishesByCategoryUseCase, SearchDishesUseCase,
    GetAvailableDishesUseCase
)
from app.application.dto import DishCreateRequest, DishUpdateRequest, DishResponse
from app.shared.responses import ResponseSchema
from app.presentation.api.dependencies.auth_dependencies import (
    get_dish_repository, get_current_user, require_role, get_history_repository,
    get_dish_subcategory_repository
)
from app.infrastructure.database.repositories import HistoryRepository
from app.infrastructure.storage.cloudinary_storage import upload_image, delete_image, extract_public_id

router = APIRouter(prefix="/api/v1/dishes", tags=["Dishes"])

# Configuración de imágenes de platos (subida a Cloudinary - funciona en contenedores de sólo lectura)
ALLOWED_DISH_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
MAX_DISH_SIZE = 3 * 1024 * 1024

def _dish_image_url(image_path: str | None) -> str | None:
    if not image_path:
        return None
    if image_path.startswith("http"):
        return image_path
    if image_path.startswith("/"):
        return image_path
    return f"/{image_path.lstrip('/')}"

def _to_dish_response(dish) -> DishResponse:
    image_path = getattr(dish, 'image_path', None)
    return DishResponse(
        id=dish.id,
        name=dish.name,
        description=dish.description,
        price=dish.price,
        estimated_time=dish.estimated_time,
        category=dish.category,
        is_available=dish.is_available,
        preparation_notes=dish.preparation_notes,
        image_path=image_path,
        image_url=_dish_image_url(image_path),
        created_at=dish.created_at,
        updated_at=dish.updated_at,
    )


async def _log_history_safe(history_repo: HistoryRepository, **kwargs):
    try:
        await history_repo.create(**kwargs)
    except Exception:
        pass

@router.post("", response_model=ResponseSchema[DishResponse], status_code=status.HTTP_201_CREATED)
async def create_dish(
    request: DishCreateRequest,
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
    history_repo: HistoryRepository = Depends(get_history_repository),
):
    """
    Create a new dish (admin only).
    
    - **name**: Dish name
    - **price**: Price in cents (> 0)
    - **estimated_time**: Estimated preparation time in seconds (> 0)
    - **category**: Dish category
    - **description**: Optional description
    - **preparation_notes**: Optional preparation notes
    """
    current_user = await require_role("ADMIN")(current_user)
    use_case = CreateDishUseCase(dish_repository)
    dish = await use_case.execute(
        name=request.name,
        price=request.price,
        estimated_time=request.estimated_time,
        category=request.category,
        description=request.description,
        preparation_notes=request.preparation_notes,
        is_available=request.is_available,
        created_by=current_user["user_id"],
    )
    await _log_history_safe(
        history_repo,
        category="PLATOS",
        action="CREADO",
        entity_type="PLATO",
        entity_id=dish.id,
        entity_name=dish.name,
        description=f"Plato '{dish.name}' creado (categoría {dish.category}, precio {dish.price/100:.2f}, {'Disponible' if dish.is_available else 'Agotado'})",
        details={"name": dish.name, "category": dish.category, "price": dish.price, "is_available": dish.is_available},
        performed_by=current_user["user_id"],
        performed_by_username=current_user.get("username"),
    )
    
    return ResponseSchema(
        success=True,
        message="Plato creado exitosamente",
        data=_to_dish_response(dish)
    )


@router.post("/{dish_id}/image", response_model=ResponseSchema[DishResponse])
async def upload_dish_image(
    dish_id: int,
    file: UploadFile = File(...),
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Sube/actualiza la imagen de un plato. Solo ADMIN. Imagen opcional pero si se envía, se guarda."""
    current_user = await require_role("ADMIN")(current_user)
    # Validar plato existe
    dish = await dish_repository.get_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Plato no encontrado")
    if file.content_type not in ALLOWED_DISH_TYPES:
        raise HTTPException(status_code=400, detail="Tipo de imagen no permitido. Use PNG, JPEG, WEBP o GIF.")
    content = await file.read()
    if len(content) > MAX_DISH_SIZE:
        raise HTTPException(status_code=400, detail="Imagen demasiado grande. Máximo 3MB.")
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Archivo vacío.")
    # Subir a Cloudinary (funciona en contenedores de sólo lectura)
    try:
        image_url = upload_image(content, folder="afenix/dishes")
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=f"Error de configuración de almacenamiento: {str(e)}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error subiendo imagen a Cloudinary: {str(e)}")
    # Borrar imagen anterior si existe en Cloudinary
    old_path = getattr(dish, 'image_path', None)
    if old_path:
        old_public_id = extract_public_id(old_path)
        if old_public_id:
            try:
                delete_image(old_public_id)
            except Exception:
                pass
    # Actualizar plato con nueva URL de Cloudinary
    new_path = image_url
    # Usar use case de actualización
    use_case = UpdateDishUseCase(dish_repository)
    updated = await use_case.execute(dish_id=dish_id, image_path=new_path, updated_by=current_user["user_id"])
    return ResponseSchema(success=True, message="Imagen actualizada correctamente", data=_to_dish_response(updated))


@router.delete("/{dish_id}/image", response_model=ResponseSchema[DishResponse])
async def delete_dish_image(
    dish_id: int,
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Elimina la imagen de un plato. Solo ADMIN."""
    current_user = await require_role("ADMIN")(current_user)
    dish = await dish_repository.get_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Plato no encontrado")
    old_path = getattr(dish, 'image_path', None)
    if old_path:
        old_public_id = extract_public_id(old_path)
        if old_public_id:
            try:
                delete_image(old_public_id)
            except Exception:
                pass
    use_case = UpdateDishUseCase(dish_repository)
    updated = await use_case.execute(dish_id=dish_id, image_path=None, updated_by=current_user["user_id"])
    return ResponseSchema(success=True, message="Imagen eliminada", data=_to_dish_response(updated))


@router.get("/{dish_id}", response_model=ResponseSchema[DishResponse])
async def get_dish(
    dish_id: int,
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Get dish by ID."""
    use_case = GetDishUseCase(dish_repository)
    dish = await use_case.execute(dish_id)
    
    return ResponseSchema(
        success=True,
        message="Plato obtenido exitosamente",
        data=_to_dish_response(dish)
    )


@router.get("", response_model=ResponseSchema[list[DishResponse]])
async def list_dishes(
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """List all dishes."""
    use_case = ListDishesUseCase(dish_repository)
    dishes = await use_case.execute(skip, limit)
    
    return ResponseSchema(
        success=True,
        message="Platos obtenidos exitosamente",
        data=[_to_dish_response(d) for d in dishes]
    )


@router.put("/{dish_id}", response_model=ResponseSchema[DishResponse])
async def update_dish(
    dish_id: int,
    request: DishUpdateRequest,
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
    history_repo: HistoryRepository = Depends(get_history_repository),
):
    """Update dish (admin only)."""
    current_user = await require_role("ADMIN")(current_user)
    use_case = UpdateDishUseCase(dish_repository)
    dish = await use_case.execute(
        dish_id=dish_id,
        name=request.name,
        price=request.price,
        estimated_time=request.estimated_time,
        category=request.category,
        description=request.description,
        is_available=request.is_available,
        preparation_notes=request.preparation_notes,
        updated_by=current_user["user_id"],
    )
    await _log_history_safe(
        history_repo,
        category="PLATOS",
        action="ACTUALIZADO",
        entity_type="PLATO",
        entity_id=dish.id,
        entity_name=dish.name,
        description=f"Plato '{dish.name}' actualizado ({'Disponible' if dish.is_available else 'Agotado'}, categoría {dish.category})",
        details={"updated_fields": request.model_dump(exclude_none=True), "name": dish.name},
        performed_by=current_user["user_id"],
        performed_by_username=current_user.get("username"),
    )
    
    return ResponseSchema(
        success=True,
        message="Plato actualizado exitosamente",
        data=_to_dish_response(dish)
    )


@router.delete("/{dish_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dish(
    dish_id: int,
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
    history_repo: HistoryRepository = Depends(get_history_repository),
):
    """Delete dish (admin only)."""
    current_user = await require_role("ADMIN")(current_user)
    dish_before = await dish_repository.get_by_id(dish_id)
    use_case = DeleteDishUseCase(dish_repository)
    await use_case.execute(dish_id)
    if dish_before:
        await _log_history_safe(
            history_repo,
            category="PLATOS",
            action="ELIMINADO",
            entity_type="PLATO",
            entity_id=dish_id,
            entity_name=dish_before.name,
            description=f"Plato '{dish_before.name}' eliminado (categoría {dish_before.category})",
            details={"name": dish_before.name, "category": dish_before.category},
            performed_by=current_user["user_id"],
            performed_by_username=current_user.get("username"),
        )


@router.get("/category/{category}", response_model=ResponseSchema[list[DishResponse]])
async def get_dishes_by_category(
    category: str,
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Get dishes by category."""
    use_case = GetDishesByCategoryUseCase(dish_repository)
    dishes = await use_case.execute(category, skip, limit)
    
    return ResponseSchema(
        success=True,
        message="Platos obtenidos exitosamente",
        data=[_to_dish_response(d) for d in dishes]
    )


@router.get("/search/query", response_model=ResponseSchema[list[DishResponse]])
async def search_dishes(
    query: str = Query(..., min_length=2),
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Search dishes by name or description."""
    use_case = SearchDishesUseCase(dish_repository)
    dishes = await use_case.execute(query, skip, limit)
    
    return ResponseSchema(
        success=True,
        message="Búsqueda completada exitosamente",
        data=[_to_dish_response(d) for d in dishes]
    )


@router.get("/available/list", response_model=ResponseSchema[list[DishResponse]])
async def get_available_dishes(
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Get available dishes."""
    use_case = GetAvailableDishesUseCase(dish_repository)
    dishes = await use_case.execute(skip, limit)
    
    return ResponseSchema(
        success=True,
        message="Platos disponibles obtenidos exitosamente",
        data=[_to_dish_response(d) for d in dishes]
    )


@router.get("/{dish_id}/subcategories", response_model=ResponseSchema[list[dict]])
async def get_dish_subcategories(
    dish_id: int,
    current_user: dict = Depends(get_current_user),
    dish_sub_repo: DishSubcategoryRepository = Depends(get_dish_subcategory_repository),
    dish_repository: DishRepository = Depends(get_dish_repository),
):
    """Get subcategories with options for a dish."""
    from sqlalchemy import select
    from app.infrastructure.database.models import SubcategoryOptionModel
    dish = await dish_repository.get_by_id(dish_id)
    if not dish:
        raise HTTPException(status_code=404, detail="Plato no encontrado")
    subcategories = await dish_sub_repo.get_subcategories_for_dish(dish_id)
    result = []
    for s in subcategories:
        opts = await dish_sub_repo.session.execute(
            select(SubcategoryOptionModel).where(
                SubcategoryOptionModel.subcategory_id == s.id,
                SubcategoryOptionModel.deleted_at.is_(None)
            ).order_by(SubcategoryOptionModel.sort_order)
        )
        options = opts.scalars().all()
        result.append({
            "id": s.id,
            "name": s.name,
            "description": s.description,
            "is_active": s.is_active,
            "options": [
                {"id": o.id, "name": o.name, "sort_order": o.sort_order} for o in options
            ]
        })
    return ResponseSchema(
        success=True,
        message="Subcategorías del plato obtenidas",
        data=result
    )
