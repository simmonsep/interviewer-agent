from fastapi import APIRouter, Request, Response
from interview_agent.api.dependencies import IdempotencyKeyDep, PrincipalDep, errors
from interview_agent.contracts.practice import UuidString
from interview_agent.storage.errors import ApiError
from .contracts import PreviewInput,CommitInput,SetEnabled
from .experience_import import ExperienceConfirmation, ExperienceImport, ExperienceImportList
from .experience_preview import ExperiencePreview, ExperiencePreviewInput, SavedExperienceList, SetExperienceTraining
from .public_sources import listing as list_public_sources, withdraw as withdraw_public_source
from .repository import BankRepository


def routes():
    router=APIRouter(prefix='/api/question-banks')
    def repo(request):return BankRepository(request.app.state.pool)
    @router.get('', responses=errors(401))
    async def listing(request:Request,user:PrincipalDep):return await repo(request).listing(user)

    @router.get('/public-sources', responses=errors(401))
    async def public_sources(request: Request, user: PrincipalDep):
        async with request.app.state.pool.connection() as conn:
            return {'items': await list_public_sources(conn, user.user_id)}

    @router.post('/public-sources/{source_id}/withdraw', responses=errors(401, 404))
    async def withdraw_source(source_id: UuidString, request: Request, user: PrincipalDep):
        async with request.app.state.pool.connection() as conn:
            if not await withdraw_public_source(conn, user.user_id, source_id):
                raise ApiError('resource_unavailable', 404)
            return {'id': source_id, 'withdrawn': True}

    @router.post('/experience-previews', status_code=201, responses=errors(400, 401, 409, 413))
    async def preview_experience(value: ExperiencePreviewInput, request: Request, response: Response,
                                 user: PrincipalDep, key: IdempotencyKeyDep) -> ExperiencePreview:
        result, created = await repo(request).preview_experience(user, key, value)
        if not created:
            response.status_code = 200
        return result

    @router.get('/experience-previews/latest', responses=errors(401))
    async def latest_experience_preview(request: Request, user: PrincipalDep) -> ExperiencePreview | None:
        return await repo(request).get_experience_preview(user)

    @router.get('/experience-previews', responses=errors(401))
    async def list_saved_experiences(request: Request, user: PrincipalDep) -> SavedExperienceList:
        return await repo(request).list_saved_experiences(user)

    @router.get('/experience-previews/{preview_id}', responses=errors(401, 404))
    async def get_experience_preview(preview_id: UuidString, request: Request, user: PrincipalDep) -> ExperiencePreview:
        return await repo(request).get_experience_preview(user, preview_id)

    @router.patch('/experience-previews/{preview_id}/training', responses=errors(400, 401, 404))
    async def set_experience_training(preview_id: UuidString, value: SetExperienceTraining,
                                      request: Request, user: PrincipalDep) -> ExperiencePreview:
        return await repo(request).set_experience_training(user, preview_id, value.enabled)

    @router.post('/experience-previews/{preview_id}/commit', status_code=201, responses=errors(400, 401, 404, 409, 413))
    async def commit_experience(preview_id: UuidString, value: ExperienceConfirmation, request: Request,
                                response: Response, user: PrincipalDep, key: IdempotencyKeyDep) -> ExperienceImport:
        result, created = await repo(request).commit_experience(user, preview_id, key, value)
        if not created:
            response.status_code = 200
        return result

    @router.get('/experience-imports', responses=errors(401))
    async def list_experience_imports(request: Request, user: PrincipalDep) -> ExperienceImportList:
        return await repo(request).list_experience_imports(user)

    @router.get('/experience-imports/{import_id}', responses=errors(401, 404))
    async def get_experience_import(import_id: UuidString, request: Request, user: PrincipalDep) -> ExperienceImport:
        return await repo(request).get_experience_import(user, import_id)

    @router.post('/imports')
    async def preview(value:PreviewInput,request:Request,response:Response,user:PrincipalDep,key:IdempotencyKeyDep):
        result,created=await repo(request).preview(user,key,value)
        response.status_code=201 if created else 200
        return result
    @router.get('/imports/{preview_id}')
    async def get_preview(preview_id:UuidString,request:Request,user:PrincipalDep):
        return await repo(request).get_preview(user,preview_id)
    @router.post('/imports/{preview_id}/commit')
    async def commit(preview_id:UuidString,value:CommitInput,request:Request,response:Response,user:PrincipalDep,key:IdempotencyKeyDep):
        result,created=await repo(request).commit(user,preview_id,key,value)
        response.status_code=201 if created else 200
        return result
    @router.get('/{bank_id}/versions/{version}')
    async def export(bank_id:UuidString,version:int,request:Request,user:PrincipalDep):
        return await repo(request).export(user,bank_id,version)
    @router.patch('/{bank_id}')
    async def enabled(bank_id:UuidString,value:SetEnabled,request:Request,user:PrincipalDep):
        await repo(request).set_enabled(user,bank_id,value)
        return await repo(request).listing(user)
    return router
