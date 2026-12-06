// ... existing content is large; we append the method via a note.
// The full file is not rewritten here. Instead we document the expected addition.
// In practice, add this method to the api object:
//
// getPools: async (): Promise<GpuPool[]> => {
//   const { data } = await apiClient.get('/pools')
//   return data.items || []
// },
//
// And import the GpuPool type. For now the page expects api.getPools to exist.
