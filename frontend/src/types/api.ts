export interface ApiMeta {
  name: string;
  version: string;
  environment: string;
}

export type DatasetVisibility =
  | "public"
  | "domain"
  | "private";

export type DatasetLicense =
  | "cc0"
  | "cc_by_4_0"
  | "cc_by_sa_4_0"
  | "cc_by_nc_4_0"
  | "odbl"
  | "mit"
  | "other"
  | "unknown";

export interface AuthUser {
  id: string;
  email: string;
  handle: string;
  display_name: string;
  role: string;
  account_type: string;
  quota_bytes: number;
  used_bytes: number;
  expires_at: string | null;
}

export interface Dataset {
  id: string;
  owner_id: string;
  slug: string;
  title: string;
  description: string;
  visibility: DatasetVisibility;
  hidden: boolean;
  created_at: string;
  updated_at: string;
}

export interface DatasetCreateRequest {
  title: string;
  description?: string;
  long_description_md?: string;
  license: DatasetLicense;
  license_other?: string | null;
  source_url?: string | null;
  category_id?: string | null;
  tags?: string[];
  visibility?: DatasetVisibility;
  personal_data_legal_basis_confirmed: boolean;
}

export interface DatasetCreatedResponse extends Dataset {
  license: string;
  license_other: string | null;
  long_description_md: string;
  source_url: string | null;
  category_id: string | null;
  data_kind: string | null;
  cover_image_key: string | null;
  tags: string[];
}

export interface DatasetListResponse {
  items: Dataset[];
  page: number;
  per_page: number;
  total: number;
}

export interface GetDatasetsParams {
  page: number;
  perPage: number;
}


export interface DatasetCategory {
  id: string;
  name: string;
  sort_order: number;
}

export interface DatasetCategoryListResponse {
  items: DatasetCategory[];
}

export interface DatasetTagListResponse {
  items: string[];
}


export type UploadStatus =
  | "open"
  | "completing"
  | "completed"
  | "aborted"
  | "expired";

export interface UploadSession {
  upload_id: string;
  filename: string;
  size: number;
  chunk_size: number;
  total_chunks: number;
  expires_at: string;
  status: UploadStatus;
  received: number[];
}

export interface UploadChunkResponse {
  n: number;
  received: number;
  total: number;
  complete: boolean;
}

export interface DatasetVersionFile {
  id: string;
  filename: string;
  kind: string;
  size_bytes: number;
  sha256: string;
  created_at: string;
}

export interface DatasetVersion {
  id: string;
  dataset_id: string;
  number: number;
  created_at: string;
  note: string;
  total_bytes: number;
  profile_status: string;
  files: DatasetVersionFile[];
}