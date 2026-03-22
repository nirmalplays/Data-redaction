import { Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';

@Injectable({
  providedIn: 'root',
})

export class RedactService {

  constructor(private http: HttpClient){}

  uploadFile(file: File, prompt: string){
    
    const formData = new FormData();
    formData.append('file', file);
    formData.append('prompt', prompt);

    return this.http.post('http://localhost:8000/redact',
      formData,
      {responseType: 'blob'}
    );
  }
}
