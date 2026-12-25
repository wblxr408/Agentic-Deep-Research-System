"""Current-change API rejection contract; no database or provider fixture."""
import unittest

import httpx
from fastapi import FastAPI
from app.api.admin import router
from app.security.auth import Principal,get_principal


class AdminAnalyticsAccess(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app=FastAPI()
        self.app.include_router(router)
        self.role='user'
        self.app.dependency_overrides[get_principal]=lambda:Principal(
            id='11111111-1111-1111-1111-111111111111',username='contract-user',auth_type='session',role=self.role)
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url='http://contract.local')

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_new_statistics_endpoints_reject_normal_user(self):
        for path in ('','/tasks','/tasks/11111111-1111-1111-1111-111111111111'):
            response=await self.client.get('/api/v1/admin/analytics'+path)
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['detail'],'administrator_required')

    async def test_admin_invalid_range_and_pagination_are_rejected_before_read(self):
        self.role='admin'
        response=await self.client.get('/api/v1/admin/analytics?start=2026-11-02&end=2026-11-01')
        self.assertEqual(response.status_code,422)
        response=await self.client.get('/api/v1/admin/analytics/tasks?limit=101')
        self.assertEqual(response.status_code,422)
        response=await self.client.get('/api/v1/admin/analytics?model='+('x'*161))
        self.assertEqual(response.status_code,422)
