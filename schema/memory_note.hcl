table "memory_note" {
  schema = schema.public
  column "id" {
    null = false
    type = bigint
    identity {
      generated = ALWAYS
    }
  }
  column "text" {
    null = false
    type = text
  }
  column "scope" {
    null    = false
    type    = text
    default = ""
  }
  column "author" {
    null    = false
    type    = text
    default = ""
  }
  column "source_url" {
    null    = false
    type    = text
    default = ""
  }
  column "created_at" {
    null    = false
    type    = timestamptz
    default = sql("now()")
  }
  column "expires_at" {
    null = true
    type = timestamptz
  }
  column "search" {
    null = true
    type = tsvector
    as {
      expr = "to_tsvector('simple'::regconfig, scope || ' ' || text)"
      type = STORED
    }
  }
  primary_key {
    columns = [column.id]
  }
  index "memory_note_search" {
    type    = GIN
    columns = [column.search]
  }
  index "memory_note_expires_at" {
    columns = [column.expires_at]
  }
}
