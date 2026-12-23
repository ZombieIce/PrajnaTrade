// Only the internal single-row, plain Snappy writer is supported.
#include <arrow/buffer.h>
#include <arrow/io/memory.h>
#include <parquet/file_reader.h>
#include <parquet/file_writer.h>
#include <iostream>
#include <iterator>

int main() {
  using namespace parquet;
  std::string raw(std::istreambuf_iterator<char>(std::cin), {});
  auto source = std::make_shared<::arrow::io::BufferReader>(::arrow::Buffer::Wrap(raw.data(), raw.size()));
  auto meta = ParquetFileReader::Open(source)->metadata();
  auto props = WriterProperties::Builder().disable_dictionary()->disable_statistics()
                   ->compression(Compression::SNAPPY)->build();
  auto builder = FileMetaDataBuilder::Make(meta->schema(), props);
  auto out = ::arrow::io::BufferOutputStream::Create().ValueOrDie();
  auto write = [&](const char* p, int64_t n) {
    if (!out->Write(p, n).ok()) throw std::runtime_error("buffer write");
  };
  write("PAR1", 4);
  int rows = meta->num_row_groups(), cols = meta->num_columns();
  std::vector<int64_t> offsets(rows * cols);
  for (int j = 0; j < cols; ++j) {
    for (int i = 0; i < rows; ++i) {
      auto c = meta->RowGroup(i)->ColumnChunk(j);
      if (c->data_page_offset() < 4 || c->total_compressed_size() <= 0 ||
          c->data_page_offset() > static_cast<int64_t>(raw.size()) - c->total_compressed_size() ||
          c->has_dictionary_page() || c->compression() != Compression::SNAPPY ||
          c->num_values() != 1 || c->is_stats_set()) return 2;
      offsets[i * cols + j] = out->Tell().ValueOrDie();
      write(raw.data() + c->data_page_offset(), c->total_compressed_size());
    }
  }
  for (int i = 0; i < rows; ++i) {
    auto group = builder->AppendRowGroup();
    group->set_num_rows(1);
    auto original = meta->RowGroup(i);
    for (int j = 0; j < cols; ++j) {
      auto c = original->ColumnChunk(j);
      group->NextColumnChunk()->Finish(1, 0, 0, offsets[i * cols + j],
          c->total_compressed_size(), c->total_uncompressed_size(),
          false, false, {}, {{Encoding::PLAIN, 1}});
    }
    group->Finish(original->total_byte_size());
  }
  WriteFileMetaData(*builder->Finish(meta->key_value_metadata()), out.get());
  auto result = out->Finish().ValueOrDie();
  std::cout.write(reinterpret_cast<const char*>(result->data()), result->size());
}
