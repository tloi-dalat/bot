table "memory_incident" {
  schema = schema.public
  column "id" {
    null = false
    type = bigint
    identity {
      generated = ALWAYS
    }
  }
  column "title" {
    null = false
    type = text
  }
  column "alertnames" {
    null    = false
    type    = text
    default = ""
  }
  column "namespaces" {
    null    = false
    type    = text
    default = ""
  }
  column "symptoms" {
    null    = false
    type    = text
    default = ""
  }
  column "cause" {
    null    = false
    type    = text
    default = ""
  }
  column "fix" {
    null    = false
    type    = text
    default = ""
  }
  column "failed_attempts" {
    null    = false
    type    = text
    default = ""
  }
  column "commands" {
    null    = false
    type    = text
    default = ""
  }
  column "resolved_by" {
    null    = false
    type    = text
    default = ""
  }
  column "thread_url" {
    null    = false
    type    = text
    default = ""
  }
  column "started_at" {
    null = true
    type = timestamptz
  }
  column "resolved_at" {
    null    = false
    type    = timestamptz
    default = sql("now()")
  }
  column "updated_at" {
    null    = false
    type    = timestamptz
    default = sql("now()")
  }
  column "search" {
    null = true
    type = tsvector
    as {
      expr = "to_tsvector('simple'::regconfig, title || ' ' || alertnames || ' ' || namespaces || ' ' || symptoms || ' ' || cause || ' ' || fix || ' ' || commands)"
      type = STORED
    }
  }
  primary_key {
    columns = [column.id]
  }
  index "memory_incident_search" {
    type    = GIN
    columns = [column.search]
  }
  index "memory_incident_resolved_at" {
    columns = [column.resolved_at]
  }
}
