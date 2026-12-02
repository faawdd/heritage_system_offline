import { createRouter, createWebHistory } from 'vue-router'

import AppLayout from '../layouts/AppLayout.vue'
import DashboardView from '../views/dashboard/DashboardView.vue'
import ReportCenterView from '../views/reports/ReportCenterView.vue'
import ProjectListView from '../views/projects/ProjectListView.vue'
import ProjectDetailView from '../views/projects/ProjectDetailView.vue'
import HeritageMapView from '../views/heritage/HeritageMapView.vue'
import HeritageStatsView from '../views/heritage/HeritageStatsView.vue'
import HeritageDetailView from '../views/heritage/HeritageDetailView.vue'
import HeritageSiteManageView from '../views/heritage/HeritageSiteManageView.vue'
import InspectionRecordsView from '../views/heritage/InspectionRecordsView.vue'
import InspectionCreateView from '../views/heritage/InspectionCreateView.vue'
import CaretakerPerformanceView from '../views/heritage/CaretakerPerformanceView.vue'
import ImmovableHeritageManageView from '../views/heritage/ImmovableHeritageManageView.vue'
import KanerjingListView from '../views/heritage/KanerjingListView.vue'
import ImmovableCollectView from '../views/collect/ImmovableCollectView.vue'
import KmlManagementView from '../views/gis/KmlManagementView.vue'
import OvkmlConvertView from '../views/gis/OvkmlConvertView.vue'
import LoginView from '../views/system/auth/LoginView.vue'
import DeepSeekConfigView from '../views/system/admin/DeepSeekConfigView.vue'
import DataManagementView from '../views/system/data/DataManagementView.vue'
import OfflineTileManagerView from '../views/system/data/OfflineTileManagerView.vue'
import UserListView from '../views/system/user/UserListView.vue'
import RoleListView from '../views/system/role/RoleListView.vue'
import PermissionCatalogView from '../views/system/role/PermissionCatalogView.vue'
import LogListView from '../views/system/log/LogListView.vue'
import AppearanceSettingsView from '../views/settings/AppearanceSettingsView.vue'
import AboutView from '../views/settings/AboutView.vue'
import { useAuthStore } from '../stores/system/authStore'

const routes = [
  {
    path: '/login',
    component: LoginView,
    meta: { requiresAuth: false }
  },
  {
    path: '/',
    component: AppLayout,
    meta: { requiresAuth: true },
    children: [
      { path: '', redirect: '/dashboard' },
      { path: 'dashboard', component: DashboardView },
      { path: 'reports', component: ReportCenterView },
      { path: 'projects', component: ProjectListView },
      { path: 'projects/:projectId', component: ProjectDetailView, props: true },
      { path: 'heritage/map', component: HeritageMapView },
      { path: 'heritage/stats', component: HeritageStatsView },
      { path: 'heritage/immovable', component: HeritageSiteManageView },
      { path: 'heritage/inspections', component: InspectionRecordsView },
      { path: 'heritage/inspections/new', component: InspectionCreateView },
      { path: 'heritage/inspections/performance', component: CaretakerPerformanceView },
      { path: 'heritage/kanerjing', component: KanerjingListView },
      { path: 'collect/immovable', component: ImmovableCollectView },
      { path: 'collect/records', component: ImmovableHeritageManageView },
      { path: 'heritage/:siteId', component: HeritageDetailView, props: true },
      { path: 'gis/kml-management', component: KmlManagementView },
      { path: 'gis/ovkml-convert', component: OvkmlConvertView },
      { path: 'settings/appearance', component: AppearanceSettingsView },
      { path: 'settings/about', component: AboutView },
      { path: 'system/users', component: UserListView, meta: { capability: 'view_users' } },
      { path: 'system/roles', component: RoleListView, meta: { capability: 'view_groups' } },
      { path: 'system/permissions', component: PermissionCatalogView, meta: { capability: ['view_groups', 'view_users'] } },
      { path: 'system/logs', component: LogListView, meta: { capability: 'view_logs' } },
      { path: 'system/ai-config', component: DeepSeekConfigView },
      { path: 'system/data-management', component: DataManagementView },
      { path: 'system/offline-maps', component: OfflineTileManagerView }
    ]
  }
]

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes
})

router.beforeEach(async (to) => {
  const authStore = useAuthStore()
  await authStore.restoreSession()

  if (to.path === '/login') {
    const mustChangePassword = authStore.user?.profile?.has_changed_password === false
    if (authStore.isAuthenticated && !mustChangePassword && to.query.login_window !== '1') {
      return '/dashboard'
    }
    return true
  }

  if (authStore.isAuthenticated && authStore.user?.profile?.has_changed_password === false) {
    return { path: '/login', query: { force_password_change: '1' } }
  }

  const requiresAuth = to.matched.some((record) => record.meta.requiresAuth !== false)
  if (requiresAuth && !authStore.isAuthenticated) {
    return {
      path: '/login',
      query: {
        redirect: to.fullPath
      }
    }
  }

  const requiresSuperAdmin = to.matched.some((record) => record.meta.requiresSuperAdmin)
  const capability = to.meta.capability
  if (capability) {
    const required = Array.isArray(capability) ? capability : [capability]
    if (!required.some(key => authStore.user?.capabilities?.[key])) return '/dashboard'
  }
  if (requiresSuperAdmin) {
    const user = authStore.user || {}
    const roles = Array.isArray(user.roles) ? user.roles : []
    const isSuperAdmin = Boolean(user.is_superuser) || roles.includes('超级管理员')
    if (!isSuperAdmin) {
      return '/dashboard'
    }
  }

  return true
})

export default router
