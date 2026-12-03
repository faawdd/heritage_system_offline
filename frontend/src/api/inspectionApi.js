import client from './client'
import { HERITAGE_REQUEST_TIMEOUT, requestMapData } from '../utils/networkRequest.js'

export async function fetchInspectionStats() {
  const response = await client.get('/api/v1/inspections/stats/')
  return response.data
}

export async function fetchInspections(params = {}) {
  const response = await client.get('/api/v1/inspections/', { params })
  return response.data
}

export async function fetchInspectionMeta(params = {}) {
  const response = await requestMapData(
    () => client.get('/api/v1/inspections/meta/', {
      params,
      timeout: HERITAGE_REQUEST_TIMEOUT
    })
  )
  return response.data
}

export async function createInspection(formData) {
  const response = await client.post('/api/v1/inspections/', formData)
  return response.data
}

export async function patchInspection(inspectionId, payload) {
  const response = await client.patch(`/api/v1/inspections/${inspectionId}/`, payload)
  return response.data
}

export async function deleteInspection(inspectionId) {
  const response = await client.delete(`/api/v1/inspections/${inspectionId}/`)
  return response.data
}

export async function fetchCaretakerPerformance(params = {}) {
  const response = await requestMapData(
    () => client.get('/api/v1/inspections/performance/', {
      params,
      timeout: HERITAGE_REQUEST_TIMEOUT
    })
  )
  return response.data
}

export async function updateCaretakerPerformance(payload) {
  const response = await client.post('/api/v1/inspections/performance/', payload)
  return response.data
}
